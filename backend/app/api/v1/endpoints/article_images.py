"""Article pictures (article master bucket) — used by Reports › MSA vs Alloc Review and MSA Option Status.

GET /article-images?gen_art=&clr=[&fresh=1]
    The option's picture when the bucket has one; otherwise the GEN_ART is checked in the ARS article
    master and every picture of the GEN_ART is returned. Rules + file names: app/services/article_images.py.
Any signed-in user (pictures + the master's GEN_ART description only, no stock or store data).
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import get_current_user
from app.services import article_images as ai

router = APIRouter(prefix="/article-images", tags=["Article images"])


@router.get("", response_model=APIResponse)
def article_images(
    gen_art: str = Query(..., description="Generic article number"),
    clr: Optional[str] = Query(None, description="Colour (ARS CLR or the old SAP colour code)"),
    fresh: bool = Query(False, description="Check the bucket and master again (skip the cache)"),
    current_user: User = Depends(get_current_user),
):
    try:
        data = ai.lookup(gen_art, clr, fresh)
    except ai.ArticleImageError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(data=data)
