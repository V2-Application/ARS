"""
article_ssn.py — POST /article-ssn: the season (SSN) of articles, for the SSN column every
report table gets (GhTable adds it next to GEN_ART / VAR_ART; user 2026-12-09: "add ssn column
in all reports"). Rules in app/services/article_ssn.py.
"""
from typing import List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.database.session import get_data_engine
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import get_current_user
from app.services import article_ssn

router = APIRouter(prefix="/article-ssn", tags=["Article SSN"])

MAX_KEYS = 5000


class SsnBody(BaseModel):
    gen_arts: Optional[List[str]] = None
    articles: Optional[List[str]] = None


# access: read — a lookup of the article master's season (POST only to carry long key lists); any signed-in user
@router.post("", response_model=APIResponse)
def article_ssn_lookup(body: SsnBody, current_user: User = Depends(get_current_user)):
    """{"opt": {"GA|CLR": ssn}, "ga": {"GA": ssn}, "art": {"ART": ssn}} — at most MAX_KEYS of each."""
    with get_data_engine().connect() as conn:
        data = article_ssn.lookup(conn, (body.gen_arts or [])[:MAX_KEYS], (body.articles or [])[:MAX_KEYS])
    return APIResponse(data=data)
