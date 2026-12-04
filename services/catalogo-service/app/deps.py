from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import Depends

from app.database import get_db_session


async def get_session(session: AsyncSession = Depends(get_db_session)) -> AsyncSession:
    return session
