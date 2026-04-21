from main import app
from fastapi.routing import Mount
for route in app.routes:
    print(f"{route.path} -> {route.__class__.__name__}")
    if isinstance(route, Mount):
        print(f"  Mounting {route.app.__class__.__name__}")
        if hasattr(route.app, 'routes'):
            for sub_route in route.app.routes:
                print(f"    {route.path}{sub_route.path}")
        else:
            print(f"    No routes attribute on {route.app}")
