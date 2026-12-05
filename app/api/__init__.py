from fastapi import APIRouter

from app.module.auth.router import router as auth_router
from app.module.users.router import router as user_router
from app.module.devices.router import router as device_router
from app.module.devices.hardware_router import router as edge_router
from app.module.things.router import router as thing_router
from app.api.v1.routes.data_handle import router as ws_router

api_router = APIRouter()

api_router.include_router(auth_router, prefix="/auths", tags=["Auths"])
api_router.include_router(user_router, prefix="/users", tags=["Users"])
api_router.include_router(device_router, prefix="/devices/client", tags=["Devices"])
api_router.include_router(edge_router, prefix="/devices/edge", tags=["Devices"])
api_router.include_router(thing_router, prefix="/things", tags=["Things"])
api_router.include_router(ws_router, prefix="/websocket", tags=["WS"])
