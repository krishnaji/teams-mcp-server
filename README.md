# Teams MCP Server

A remote [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server that enables AI assistants to post messages to Microsoft Teams channels on behalf of authenticated users. Built with [FastMCP](https://gofastmcp.com/) and deployed to Google Cloud Run.

## Architecture

```
┌─────────────────┐         ┌──────────────────────────┐         ┌──────────────────┐
│   MCP Client    │         │   Teams MCP Server       │         │  Microsoft       │
│                 │         │   (Cloud Run)            │         │                  │
│  • Gemini       │  OAuth  │                          │  OBO    │  Entra ID        │
│    Enterprise   │         │                          │         │                  │
│  • MCP Inspector│◄───────►│  FastMCP + AzureProvider │◄───────►│  (Azure AD)      │
│  • Gemini CLI   │  Proxy  │                          │  Token  │                  │
│                 │         │  PKCEInjection Middleware │  Swap   │                  │
└─────────────────┘         └──────────┬───────────────┘         └──────────────────┘
                                       │
                                       │ Bearer Token
                                       ▼
                            ┌──────────────────────────┐
                            │   Microsoft Graph API    │
                            │                          │
                            │   POST /teams/{id}/      │
                            │     channels/{id}/       │
                            │       messages           │
                            └──────────────────────────┘
```

### How Authentication Works

This server uses a **dual-layer OAuth Proxy** pattern:

1. **Client ↔ MCP Server**: The MCP client authenticates via the server's own OAuth endpoints (`/authorize`, `/token`). Clients register dynamically via [RFC 7591 Dynamic Client Registration](https://datatracker.ietf.org/doc/html/rfc7591) at `/register`.

2. **MCP Server ↔ Entra ID**: The server proxies the OAuth flow to Microsoft Entra ID. After the user authenticates, the server stores the Entra token and issues its own lightweight JWT to the client.

3. **On-Behalf-Of (OBO) Exchange**: When a tool is called, the server exchanges the stored Entra token for a Microsoft Graph API token via the [OBO flow](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-on-behalf-of-flow), allowing it to call Graph APIs on the user's behalf.

## Available Tools

| Tool | Description | Parameters |
|------|-------------|------------|
| `post_teams_message` | Posts a message to a Microsoft Teams channel on behalf of the authenticated user | `team_id` (str), `channel_id` (str), `message` (str) |

## Prerequisites

- **Python 3.13+**
- **Microsoft Entra ID (Azure AD) App Registration** with:
  - Delegated API permissions: `ChannelMessage.Send`, `User.Read`, and others as needed
  - Admin consent granted for the organization
  - A client secret
  - `accessTokenAcceptedVersion` set to `2` in the manifest
  - An "Expose an API" scope named `mcp-access` under `api://<client-id>`
- **Google Cloud** project with Cloud Run enabled (for deployment)

## Local Development

### 1. Clone and Install

```bash
git clone <repo-url>
cd teams-mcp
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure Environment

Create a `.env` file:

```env
ENTRA_CLIENT_ID=your-entra-app-client-id
ENTRA_CLIENT_SECRET=your-entra-client-secret
ENTRA_TENANT_ID=your-entra-tenant-id
PORT=8080
BASE_URL=http://localhost:8080
```

### 3. Configure Entra ID App Registration

In the [Azure Portal](https://portal.azure.com/) → App registrations → Your app:

**API Permissions** (Delegated):
| Permission | Type | Admin Consent |
|------------|------|---------------|
| `ChannelMessage.Send` | Delegated | Yes |
| `ChannelMessage.Edit` | Delegated | No |
| `ChannelMessage.Read.All` | Delegated | Yes |
| `ChannelMessage.ReadWrite` | Delegated | Yes |
| `User.Read` | Delegated | No |

**Expose an API**:
- Application ID URI: `api://<your-client-id>`
- Add scope: `mcp-access` (Admins and users can consent)

**Authentication** → Redirect URIs (Web):
| URI | Purpose |
|-----|---------|
| `http://localhost:8080/auth/callback` | Local development |
| `http://localhost:6274/oauth/callback` | MCP Inspector |
| `https://<your-cloud-run-url>/auth/callback` | Cloud Run deployment |
| `https://vertexaisearch.cloud.google.com/oauth-redirect` | Gemini Enterprise |

**Manifest**:
```json
{
  "accessTokenAcceptedVersion": 2
}
```

### 4. Run Locally

```bash
python main.py
```

The server starts at `http://localhost:8080` with the MCP endpoint at `/mcp`.

### 5. Test with MCP Inspector

```bash
npx -y @modelcontextprotocol/inspector --transport http --server-url http://localhost:8080/mcp
```

Open the inspector URL in your browser. It will handle Dynamic Client Registration and OAuth automatically.

## Cloud Run Deployment

### 1. Deploy

```bash
bash deploy.sh
```

This builds the Docker image via Cloud Build and deploys it to Cloud Run.

### 2. Set Environment Variables

In the Google Cloud Console → Cloud Run → teams-mcp → Edit & Deploy New Revision → Variables:

| Variable | Value |
|----------|-------|
| `ENTRA_CLIENT_ID` | Your Entra app client ID |
| `ENTRA_CLIENT_SECRET` | Your Entra client secret |
| `ENTRA_TENANT_ID` | Your Entra tenant ID |
| `BASE_URL` | `https://<your-service>.run.app` (root URL, no `/mcp` suffix) |
| `PORT` | `8080` |

> **Important**: `BASE_URL` must be the root URL of your Cloud Run service (e.g., `https://teams-mcp-554514247611.us-central1.run.app`), NOT including `/mcp`.

### 3. Update Entra Redirect URI

Add your Cloud Run callback URL to the Entra app registration:
```
https://<your-service>.run.app/auth/callback
```

### 4. Test Remote Deployment

```bash
npx -y @modelcontextprotocol/inspector --transport http --server-url https://<your-service>.run.app/mcp
```

## Gemini Enterprise Configuration

Gemini Enterprise requires manual OAuth configuration since it doesn't fully support MCP's Dynamic Client Registration flow.

### Step 1: Register a Client

```bash
curl -s -X POST https://<your-service>.run.app/register \
  -H "Content-Type: application/json" \
  -d '{"redirect_uris":["https://vertexaisearch.cloud.google.com/oauth-redirect"],"client_name":"Gemini Enterprise"}' \
  | python3 -m json.tool
```

Save the returned `client_id` and `client_secret`.

### Step 2: Configure in Gemini Enterprise

| Field | Value |
|-------|-------|
| MCP Server URL | `https://<your-service>.run.app/mcp` |
| Authorization URL | `https://<your-service>.run.app/authorize` |
| Authorization URL Parameters | *(leave blank)* |
| Token URL | `https://<your-service>.run.app/token` |
| Client ID | *(from Step 1)* |
| Client Secret | *(from Step 1)* |
| Scopes | `mcp-access` |

> **Important**: The Authorization URL and Token URL must point to **your MCP server**, NOT to `login.microsoftonline.com`. The server proxies the OAuth flow to Entra ID internally.

> **⚠️ Note**: Client registrations are stored in the container's ephemeral filesystem. If the Cloud Run instance restarts or scales, you'll need to re-register the client (repeat Step 1) and update the credentials in Gemini. For production use, consider configuring a persistent store (e.g., Redis, Cloud SQL) for the FastMCP OAuth proxy.

## Server Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/mcp` | POST | MCP Streamable HTTP transport (requires auth) |
| `/authorize` | GET | OAuth 2.0 authorization endpoint |
| `/token` | POST | OAuth 2.0 token exchange endpoint |
| `/register` | POST | Dynamic Client Registration (RFC 7591) |
| `/auth/callback` | GET | OAuth callback from Entra ID |
| `/.well-known/oauth-authorization-server` | GET | OAuth server metadata (auto-generated by FastMCP) |
| `/.well-known/mcp-configuration` | GET | MCP server discovery metadata |
| `/.well-known/agent.json` | GET | Agent discovery metadata |

## PKCE Injection Middleware

The MCP specification mandates [PKCE (RFC 7636)](https://datatracker.ietf.org/doc/html/rfc7636) for all OAuth flows. Some MCP clients (e.g., Gemini Enterprise) don't send PKCE parameters. The `PKCEInjectionMiddleware` transparently handles this:

- **`/authorize`**: If `code_challenge` is missing, generates a `code_verifier`/`code_challenge` pair, injects `code_challenge` into the query string, and stores the `code_verifier`.
- **`/token`**: If `code_verifier` is missing in the form body, injects the stored `code_verifier`.

This ensures compatibility with clients that don't implement PKCE while maintaining spec compliance with the MCP SDK.

## Project Structure

```
teams-mcp/
├── main.py              # MCP server, tools, OAuth config, PKCE middleware
├── requirements.txt     # Python dependencies
├── Dockerfile           # Container image definition
├── deploy.sh            # Cloud Run deployment script
├── .env                 # Local environment variables (not deployed)
├── .dockerignore        # Files excluded from Docker build
└── inspect_routes.py    # Debug utility for inspecting ASGI routes
```

## Troubleshooting

### `Failed to resolve dependency 'graph_token'`
**Cause**: Missing `aiohttp` package. The `azure-identity` async `OnBehalfOfCredential` requires it for HTTP transport.
**Fix**: Ensure `aiohttp` is in `requirements.txt` and redeploy.

### `401 Unauthorized` / `invalid_token` on `/mcp`
**Cause**: The client is sending a token the server doesn't recognize. Common when:
- The client is authenticating directly with Entra instead of through the MCP server's proxy
- The client's OAuth credentials (from DCR) have expired due to container restart

**Fix**: Ensure Authorization URL and Token URL point to the MCP server, not `login.microsoftonline.com`. Re-register the client if the container restarted.

### `code_challenge: Field required`
**Cause**: The MCP client doesn't send PKCE parameters and the PKCE middleware isn't active.
**Fix**: Ensure `pkce_middleware` is included in the middleware list in `main.py`.

### `AADSTS700016: Application with identifier '...' was not found`
**Cause**: The MCP client is sending a DCR-generated `client_id` directly to Entra, bypassing the proxy.
**Fix**: Ensure the Authorization URL in your client config points to `https://<your-service>.run.app/authorize`, not to `login.microsoftonline.com`.

### `AADSTS65001` / Admin Consent Not Granted
**Cause**: The required Graph API permissions haven't been admin-consented in Entra.
**Fix**: In Azure Portal → App registrations → API permissions → Click "Grant admin consent".

## License

MIT
