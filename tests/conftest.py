from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession

# Ensure backend/app is importable regardless of pytest working directory
_BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.db import build_engine, build_sessionmaker, init_db  # noqa: E402
from app.security import CryptoBox  # noqa: E402

TEST_PEPPER = "test-pepper-secret-0123456789abcdef"


@pytest_asyncio.fixture
async def crypto_box() -> CryptoBox:
    return CryptoBox(Fernet.generate_key().decode("utf-8"))


@pytest_asyncio.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    engine = build_engine("sqlite+aiosqlite:///:memory:")
    await init_db(engine)
    session_factory = build_sessionmaker(engine)
    async with session_factory() as session:
        yield session
    await engine.dispose()
