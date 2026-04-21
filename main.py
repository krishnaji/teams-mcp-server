import httpx
import hashlib
import secrets
import logging
from base64 import urlsafe_b64encode
from urllib.parse import urlencode, parse_qs, urlparse

from pydantic_settings import BaseSettings, SettingsConfigDict
from fastmcp import FastMCP
from fastmcp.server.auth.providers.azure import AzureProvider, EntraOBOToken

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)

# Define Auth Settings to load the env parameters safely
class AuthSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")
    
    ENTRA_CLIENT_ID: str
    ENTRA_CLIENT_SECRET: str
    ENTRA_TENANT_ID: str
    PORT: int = 8080
    BASE_URL: str = "http://localhost:8080"

settings = AuthSettings()

# The AzureProvider handles the backend Proxy Oauth flow 
auth_provider = AzureProvider(
    client_id=settings.ENTRA_CLIENT_ID,
    client_secret=settings.ENTRA_CLIENT_SECRET,
    tenant_id=settings.ENTRA_TENANT_ID,
    base_url=settings.BASE_URL, # REQUIRED: Needs to match the actual port we serve on so discovery succeeds
    required_scopes=["mcp-access"], # Your API scope defined in Entra ID
    # Request proper graph API scopes for OBO exchange token
    additional_authorize_scopes=[
        "https://graph.microsoft.com/ChannelMessage.Send",
        "offline_access" # Enables refresh tokens
    ]
)

mcp = FastMCP("TeamsMCP", auth=auth_provider)

@mcp.tool()
async def post_teams_message(
    team_id: str, 
    channel_id: str, 
    message: str,
    graph_token: str = EntraOBOToken(["https://graph.microsoft.com/ChannelMessage.Send"])
) -> str:
    """
    Posts a new message to a specific Microsoft Teams channel on behalf of the user.
    
    Args:
        team_id: The ID of the Microsoft Team (Group ID).
        channel_id: The ID of the Channel within the Team.
        message: The textual content you want to send.
        
    Returns:
        Status indicating whether the message text was delivered successfully to Teams.
    """
    url = f"https://graph.microsoft.com/v1.0/teams/{team_id}/channels/{channel_id}/messages"
    
    headers = {
        "Authorization": f"Bearer {graph_token}",
        "Content-Type": "application/json"
    }
    
    payload = {
        "body": {
            "contentType": "text",
            "content": message
        }
    }
    
    async with httpx.AsyncClient() as client:
        response = await client.post(url, headers=headers, json=payload)
        
        if response.status_code == 201:
            return f"Success! Message posted to channel `{channel_id}`."
        else:
            return f"Failed to post message. Status Code: {response.status_code}. Response: {response.text}"

# --- Custom routes ---

from starlette.requests import Request
from starlette.responses import JSONResponse

@mcp.custom_route("/.well-known/mcp-configuration", methods=["GET"])
@mcp.custom_route("/.well-known/agent.json", methods=["GET"])
async def mcp_configuration(request: Request) -> JSONResponse:
    base = settings.BASE_URL.rstrip("/")
    return JSONResponse({
        "mcpVersion": "2024-11-05",
        "capabilities": {
            "tools": {},
            "resources": {}
        },
        "securitySchemes": {
            "oauth2": {
                "type": "oauth2",
                "flows": {
                    "authorizationCode": {
                        "authorization_url": f"{base}/authorize",
                        "token_url": f"{base}/token",
                        "scopes": ["mcp-access"]
                    }
                }
            }
        }
    })

# --- PKCE Injection Middleware ---
# Some MCP clients (e.g. Gemini Enterprise) don't send PKCE parameters,
# but the MCP SDK requires them. This middleware transparently injects
# PKCE when the client omits it.

from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.datastructures import QueryParams, MutableHeaders
from urllib.parse import urlencode, parse_qs, urlparse, urlunparse

# In-memory store for server-generated PKCE verifiers, keyed by state
_pkce_store: dict[str, str] = {}


class PKCEInjectionMiddleware:
    """ASGI middleware that injects PKCE parameters for clients that don't provide them.
    
    - On /authorize: if code_challenge is missing, generates a code_verifier/code_challenge
      pair, injects code_challenge into the query string, and stores the code_verifier keyed
      by the client's state parameter.
    - On /token: if code_verifier is missing in the form body, looks up the stored
      code_verifier and injects it.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")

        if path == "/authorize" and scope["method"] == "GET":
            await self._handle_authorize(scope, receive, send)
        elif path == "/token" and scope["method"] == "POST":
            await self._handle_token(scope, receive, send)
        else:
            await self.app(scope, receive, send)

    async def _handle_authorize(self, scope: Scope, receive: Receive, send: Send):
        query_string = scope.get("query_string", b"").decode("utf-8")
        params = parse_qs(query_string, keep_blank_values=True)

        if "code_challenge" not in params:
            # Generate PKCE pair
            code_verifier = secrets.token_urlsafe(64)
            challenge_bytes = hashlib.sha256(code_verifier.encode()).digest()
            code_challenge = urlsafe_b64encode(challenge_bytes).decode().rstrip("=")

            # Store verifier keyed by state (or client_id as fallback)
            state = params.get("state", [None])[0]
            client_id = params.get("client_id", [None])[0]
            store_key = state or client_id or "default"
            _pkce_store[store_key] = code_verifier

            logger.info("PKCE injection: generated code_challenge for state=%s", store_key[:16] if store_key else "none")

            # Inject code_challenge into query string
            params["code_challenge"] = [code_challenge]
            params["code_challenge_method"] = ["S256"]
            
            # Flatten params back to query string
            flat_params = {k: v[0] for k, v in params.items()}
            new_query_string = urlencode(flat_params)
            scope["query_string"] = new_query_string.encode("utf-8")

        await self.app(scope, receive, send)

    async def _handle_token(self, scope: Scope, receive: Receive, send: Send):
        # We need to read the body, possibly modify it, then provide it to the app
        body_chunks = []
        
        async def receive_wrapper():
            message = await receive()
            if message["type"] == "http.request":
                body_chunks.append(message.get("body", b""))
            return message

        # Read the full body first
        body = b""
        more_body = True
        while more_body:
            message = await receive()
            body += message.get("body", b"")
            more_body = message.get("more_body", False)

        form_data = parse_qs(body.decode("utf-8"), keep_blank_values=True)

        if "code_verifier" not in form_data and form_data.get("grant_type", [None])[0] == "authorization_code":
            # Look up stored verifier - try state first, then client_id
            # For token exchange, we use the authorization code to find the state
            # But since we don't have state here, try client_id
            client_id = form_data.get("client_id", [None])[0]
            
            # Try to find the verifier by any stored key
            code_verifier = None
            for key in list(_pkce_store.keys()):
                code_verifier = _pkce_store.pop(key, None)
                if code_verifier:
                    break
            
            if code_verifier:
                form_data["code_verifier"] = [code_verifier]
                logger.info("PKCE injection: injected code_verifier for client_id=%s", client_id)
            else:
                logger.warning("PKCE injection: no stored code_verifier found for client_id=%s", client_id)

            # Rebuild the body
            flat_params = {k: v[0] for k, v in form_data.items()}
            body = urlencode(flat_params).encode("utf-8")

        # Create a new receive that returns the (possibly modified) body
        body_sent = False
        async def modified_receive():
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            # Shouldn't be called again, but handle gracefully
            return {"type": "http.request", "body": b"", "more_body": False}

        # Update content-length header
        headers = MutableHeaders(scope=scope)
        headers["content-length"] = str(len(body))

        await self.app(scope, modified_receive, send)


# --- Server startup ---

from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware

cors_middleware = Middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["mcp-session-id"],
)

pkce_middleware = Middleware(PKCEInjectionMiddleware)

if __name__ == "__main__":
    mcp.run(
        transport="http",
        host="0.0.0.0",
        port=settings.PORT,
        path="/mcp",
        middleware=[cors_middleware, pkce_middleware],
    )
