"""HTTP adapter for the cross-domain account summary."""
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import get_session
from app.modules.auth.dependencies import get_current_user_id
from app.usecases.factories import build_profile_assets_usecase
from app.usecases.profile_assets import ProfileAssetsSummary, ProfileAssetsUseCase


router = APIRouter(prefix="/api/v1/profile", tags=["个人中心聚合接口"])


def get_profile_assets_usecase(
    session: AsyncSession = Depends(get_session),
) -> ProfileAssetsUseCase:
    return build_profile_assets_usecase(session)


@router.get("/summary", response_model=ProfileAssetsSummary)
async def get_profile_summary(
    user_id: Annotated[int, Depends(get_current_user_id)],
    usecase: ProfileAssetsUseCase = Depends(get_profile_assets_usecase),
) -> ProfileAssetsSummary:
    """获取当前用户五类个人中心资产的全量聚合统计。"""
    return await usecase.get_summary(user_id)
