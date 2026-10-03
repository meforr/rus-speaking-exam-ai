from fastapi import APIRouter
from backend.app.api.routes.auth import router as auth_router
from backend.app.api.routes.exam import router as exam_router
from backend.app.api.routes.teacher import router as teacher_router
from backend.app.api.routes.tasks import router as tasks_router
from backend.app.api.routes.evaluate import router as evaluate_router
from backend.app.api.routes.health import router as health_router

api_router = APIRouter(prefix="/api")
api_router.include_router(auth_router)
api_router.include_router(exam_router)
api_router.include_router(teacher_router)
api_router.include_router(tasks_router, tags=["tasks"])
api_router.include_router(evaluate_router, tags=["evaluation"])
api_router.include_router(health_router, tags=["health"])

__all__ = ["api_router"]
