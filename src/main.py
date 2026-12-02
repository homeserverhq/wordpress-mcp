import os
import sys
from contextvars import ContextVar
from typing import Any, Literal, Optional

from fastmcp import FastMCP, Context
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from toon_mcp import json_to_toon

from .client import WordPressClient

_current_user_token: ContextVar[Optional[str]] = ContextVar(
    "current_user_token", default=None
)

ALLOW_ALL_AGGREGATE = os.getenv("ALLOW_ALL_AGGREGATE", "false").lower() in ("true", "1", "yes")
IS_STATEFUL = os.getenv("IS_STATEFUL", "true").lower() in ("true", "1", "yes")

# =============================================================================
# Literal Type Aliases — closed sets for every enum-like parameter
# =============================================================================

CreateStatus = Literal["publish", "future", "draft", "pending", "private"]
PostStatus = Literal["publish", "future", "draft", "pending", "private", "trash"]
PostFormat = Literal["standard", "aside", "chat", "gallery", "link", "image", "quote", "status", "video", "audio"]
OpenClosed = Literal["open", "closed"]
CommentStatus = Literal["approve", "hold", "spam", "trash"]
OrderDir = Literal["asc", "desc"]
PostOrderby = Literal["author", "comment_count", "date", "id", "include", "menu_order", "modified", "parent", "relevance", "slug", "status", "title", "type", "rand"]
TaxonomyOrderby = Literal["id", "include", "name", "slug", "term_group", "description", "count"]
UserOrderby = Literal["id", "include", "name", "registered_date", "slug", "email", "url"]
UserRole = Literal["administrator", "editor", "author", "contributor", "subscriber"]
SearchType = Literal["post", "page", "post_tag", "category", "attachment", "wp_block", "wp_navigation"]


class AuthMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            auth_header = headers.get(b"authorization", b"").decode()
            if auth_header.startswith("Bearer "):
                token = auth_header[7:]
                _current_user_token.set(token)
        await self.app(scope, receive, send)


mcp = FastMCP("wordpress-mcp-server")

_client: Optional[WordPressClient] = None


def get_client() -> WordPressClient:
    global _client
    if _client is None:
        _client = WordPressClient()
    return _client


def get_user_token() -> Optional[str]:
    return _current_user_token.get()


def _moved_to_trash_response(kind: str, item_id: int) -> dict[str, Any]:
    return {
        "id": item_id,
        "trashed": True,
        "status": "trash",
        "message": (
            f"The {kind} (ID {item_id}) was moved to the trash. "
            "It was NOT permanently deleted. "
            f"The user must empty the WordPress trash to delete the {kind} permanently."
        ),
    }


def _permanently_deleted_response(kind: str, item_id: int) -> dict[str, Any]:
    return {
        "id": item_id,
        "deleted": True,
        "message": (
            f"The {kind} (ID {item_id}) was permanently deleted. "
            "WordPress does not support trashing this item type."
        ),
    }


# =============================================================================
# Pydantic Contract Models
# =============================================================================

class CreatePostParam(BaseModel):
    title: str
    content: str
    status: CreateStatus
    slug: str = ""
    author: int = 0
    categories: list = []
    tags: list = []
    featured_media: int = 0
    comment_status: OpenClosed = "open"
    ping_status: OpenClosed = "open"
    format: PostFormat = "standard"
    password: str = ""


class UpdatePostParam(BaseModel):
    id: int
    title: Optional[str] = None
    content: Optional[str] = None
    status: Optional[PostStatus] = None
    slug: Optional[str] = None
    author: Optional[int] = None
    categories: Optional[list] = None
    tags: Optional[list] = None
    featured_media: Optional[int] = None
    comment_status: Optional[OpenClosed] = None
    ping_status: Optional[OpenClosed] = None
    format: Optional[PostFormat] = None
    password: Optional[str] = None


class CreatePageParam(BaseModel):
    title: str
    content: str
    status: CreateStatus
    slug: str = ""
    parent: int = 0
    menu_order: int = 0
    author: int = 0
    featured_media: int = 0
    comment_status: OpenClosed = "closed"
    ping_status: OpenClosed = "open"
    template: str = ""
    password: str = ""


class UpdatePageParam(BaseModel):
    id: int
    title: Optional[str] = None
    content: Optional[str] = None
    status: Optional[PostStatus] = None
    slug: Optional[str] = None
    parent: Optional[int] = None
    menu_order: Optional[int] = None
    author: Optional[int] = None
    featured_media: Optional[int] = None
    comment_status: Optional[OpenClosed] = None
    ping_status: Optional[OpenClosed] = None
    template: Optional[str] = None
    password: Optional[str] = None


class CreateCategoryParam(BaseModel):
    name: str
    slug: str
    description: str = ""
    parent: int = 0


class UpdateCategoryParam(BaseModel):
    id: int
    name: Optional[str] = None
    slug: Optional[str] = None
    description: Optional[str] = None
    parent: Optional[int] = None


class CreateTagParam(BaseModel):
    name: str
    slug: str
    description: str = ""


class UpdateTagParam(BaseModel):
    id: int
    name: Optional[str] = None
    slug: Optional[str] = None
    description: Optional[str] = None


class CreateCommentParam(BaseModel):
    post: int
    content: str
    status: CommentStatus
    parent: int = 0
    author_name: str = ""
    author_url: str = ""


class UpdateCommentParam(BaseModel):
    id: int
    content: Optional[str] = None
    status: Optional[CommentStatus] = None
    author_name: Optional[str] = None
    author_url: Optional[str] = None


class CreateNavigationParam(BaseModel):
    title: str
    status: CreateStatus
    slug: str = ""
    content: str = ""
    template: str = ""


class UpdateNavigationParam(BaseModel):
    id: int
    title: Optional[str] = None
    status: Optional[CreateStatus] = None
    slug: Optional[str] = None
    content: Optional[str] = None
    template: Optional[str] = None


class CreateBlockParam(BaseModel):
    title: str
    content: str
    status: CreateStatus
    slug: str = ""
    template: str = ""


class UpdateBlockParam(BaseModel):
    id: int
    title: Optional[str] = None
    content: Optional[str] = None
    status: Optional[CreateStatus] = None
    slug: Optional[str] = None
    template: Optional[str] = None


# =============================================================================
# Posts Tools
# =============================================================================

@mcp.tool(
    tags={'basic', 'wordpress'}, annotations=ToolAnnotations(title="List All Posts", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_posts(
    include_all_fields: bool = False,
    status: str = "",
    per_page: int = 10,
    page: int = 1,
    search: str = "",
    author: str = "",
    orderby: PostOrderby = "date",
    order: OrderDir = "desc",
    ctx: Context = None
) -> dict[str, Any]:
    """List all post records.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
        status: publish, future, draft, pending, private, or trash.
        per_page: Maximum number of posts to return. (Default: 10)
        page: Page number for pagination.
        search: Search keyword.
        author: Filter by author user ID(s). Single ID or comma-separated IDs as a string.
        orderby: author, comment_count, date, id, include, menu_order, modified, parent, relevance, slug, status, title, type, or rand. (Default: date)
        order: asc or desc. (Default: desc)
    """
    data = await get_client().list_all_posts(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        status=status,
        per_page=per_page,
        page=page,
        search=search,
        author=author,
        orderby=orderby,
        order=order,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={'basic', 'wordpress'}, annotations=ToolAnnotations(title="Get Post By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_post_by_id(
    id: int,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a single post by its ID.

    Args:
        id: The unique ID of the post.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_post_by_id(
        id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={'basic', 'wordpress'}, annotations=ToolAnnotations(title="Create Post", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def create_post(
    title: str,
    content: str,
    status: CreateStatus,
    slug: str = "",
    author: int = 0,
    categories: list[int] = None,
    tags: list[int] = None,
    featured_media: int = 0,
    comment_status: OpenClosed = "open",
    ping_status: OpenClosed = "open",
    format: PostFormat = "standard",
    password: str = "",
    ctx: Context = None
) -> dict[str, Any]:
    """Create a new post.

    Args:
        title: Title of the new post.
        content: Content of the post.
        status: publish, future, draft, pending, or private. New posts cannot be created in the trash.
        slug: URL-friendly slug.
        author: Author user ID.
        categories: List of category IDs.
        tags: List of tag IDs.
        featured_media: Featured image media ID.
        password: Password protection.
    """
    if categories is None:
        categories = []
    if tags is None:
        tags = []
    params = CreatePostParam(
        title=title, content=content, status=status,
        slug=slug, author=author, categories=categories,
        tags=tags, featured_media=featured_media,
        comment_status=comment_status, ping_status=ping_status,
        format=format, password=password,
    )
    return await get_client().create_post(
        params.model_dump(exclude_unset=True), get_user_token(),
        include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={'basic', 'wordpress'}, annotations=ToolAnnotations(title="Update Post", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def update_post(
    id: int,
    title: str = None,
    content: str = None,
    status: Optional[PostStatus] = None,
    slug: str = None,
    author: int = None,
    categories: list[int] = None,
    tags: list[int] = None,
    featured_media: int = None,
    comment_status: Optional[OpenClosed] = None,
    ping_status: Optional[OpenClosed] = None,
    format: Optional[PostFormat] = None,
    password: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update an existing post.

    Args:
        id: The unique ID of the post to update.
        title: New title for the post.
        content: New content for the post.
        status: publish, future, draft, pending, private, or trash. Setting trash moves the post to the trash; permanent deletion is not supported.
        slug: New URL-friendly slug.
        author: New author user ID.
        categories: New list of category IDs.
        tags: New list of tag IDs.
        featured_media: New featured image media ID.
        comment_status: open or closed.
        ping_status: open or closed.
        format: standard, aside, chat, gallery, link, image, quote, status, video, or audio.
        password: New password protection.
    """
    if status == "trash":
        await get_client().delete_post_by_id(id, get_user_token())
        return _moved_to_trash_response("post", id)
    payload = {}
    if title is not None:
        payload["title"] = title
    if content is not None:
        payload["content"] = content
    if status is not None:
        payload["status"] = status
    if slug is not None:
        payload["slug"] = slug
    if author is not None:
        payload["author"] = author
    if categories is not None:
        payload["categories"] = categories
    if tags is not None:
        payload["tags"] = tags
    if featured_media is not None:
        payload["featured_media"] = featured_media
    if comment_status is not None:
        payload["comment_status"] = comment_status
    if ping_status is not None:
        payload["ping_status"] = ping_status
    if format is not None:
        payload["format"] = format
    if password is not None:
        payload["password"] = password
    return await get_client().update_post(id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(
    tags={'basic', 'wordpress'}, annotations=ToolAnnotations(title="Delete Post By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
)
async def delete_post_by_id(
    id: int,
    ctx: Context = None
) -> dict[str, Any]:
    """Move a post to the trash.

    Permanent deletion is not supported. The user must empty the WordPress
    trash to delete the post permanently.

    Args:
        id: The unique ID of the post to delete.
    """
    await get_client().delete_post_by_id(id, get_user_token())
    return _moved_to_trash_response("post", id)


# =============================================================================
# Pages Tools
# =============================================================================

@mcp.tool(
    tags={'basic', 'wordpress'}, annotations=ToolAnnotations(title="List All Pages", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_pages(
    include_all_fields: bool = False,
    status: str = "",
    per_page: int = 10,
    page: int = 1,
    search: str = "",
    author: str = "",
    parent: int = 0,
    orderby: PostOrderby = "date",
    order: OrderDir = "desc",
    ctx: Context = None
) -> dict[str, Any]:
    """List all page records.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
        status: publish, future, draft, pending, private, or trash.
        per_page: Maximum number of pages to return. (Default: 10)
        page: Page number for pagination.
        search: Search keyword.
        author: Filter by author user ID(s). Single ID or comma-separated IDs as a string.
        parent: Filter by parent page ID. 0 means no filter.
        orderby: author, comment_count, date, id, include, menu_order, modified, parent, relevance, slug, status, title, type, or rand. (Default: date)
        order: asc or desc. (Default: desc)
    """
    data = await get_client().list_all_pages(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        status=status,
        per_page=per_page,
        page=page,
        search=search,
        author=author,
        parent=parent,
        orderby=orderby,
        order=order,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={'basic', 'wordpress'}, annotations=ToolAnnotations(title="Get Page By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_page_by_id(
    id: int,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a single page by its ID.

    Args:
        id: The unique ID of the page.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_page_by_id(
        id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={'basic', 'wordpress'}, annotations=ToolAnnotations(title="Create Page", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def create_page(
    title: str,
    content: str,
    status: CreateStatus,
    slug: str = "",
    parent: int = 0,
    menu_order: int = 0,
    author: int = 0,
    featured_media: int = 0,
    comment_status: OpenClosed = "closed",
    ping_status: OpenClosed = "open",
    template: str = "",
    password: str = "",
    ctx: Context = None
) -> dict[str, Any]:
    """Create a new page.

    Args:
        title: Title of the new page.
        content: Content of the page.
        status: publish, future, draft, pending, or private. New pages cannot be created in the trash.
        slug: URL-friendly slug.
        parent: Parent page ID for hierarchical pages.
        menu_order: Order for menu placement.
        author: Author user ID.
        featured_media: Featured image media ID.
        password: Password protection.
    """
    params = CreatePageParam(
        title=title, content=content, status=status,
        slug=slug, parent=parent, menu_order=menu_order,
        author=author, featured_media=featured_media,
        comment_status=comment_status, ping_status=ping_status,
        template=template, password=password,
    )
    return await get_client().create_page(
        params.model_dump(exclude_unset=True), get_user_token(),
        include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={'basic', 'wordpress'}, annotations=ToolAnnotations(title="Update Page", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def update_page(
    id: int,
    title: str = None,
    content: str = None,
    status: Optional[PostStatus] = None,
    slug: str = None,
    parent: int = None,
    menu_order: int = None,
    author: int = None,
    featured_media: int = None,
    comment_status: Optional[OpenClosed] = None,
    ping_status: Optional[OpenClosed] = None,
    template: str = None,
    password: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update an existing page.

    Args:
        id: The unique ID of the page to update.
        title: New title for the page.
        content: New content for the page.
        status: publish, future, draft, pending, private, or trash. Setting trash moves the page to the trash; permanent deletion is not supported.
        slug: New URL-friendly slug.
        parent: New parent page ID.
        menu_order: New menu order.
        author: New author user ID.
        featured_media: New featured image media ID.
        comment_status: open or closed.
        ping_status: open or closed.
        template: New template file name. Empty string means default theme template.
        password: New password protection.
    """
    if status == "trash":
        await get_client().delete_page_by_id(id, get_user_token())
        return _moved_to_trash_response("page", id)
    payload = {}
    if title is not None:
        payload["title"] = title
    if content is not None:
        payload["content"] = content
    if status is not None:
        payload["status"] = status
    if slug is not None:
        payload["slug"] = slug
    if parent is not None:
        payload["parent"] = parent
    if menu_order is not None:
        payload["menu_order"] = menu_order
    if author is not None:
        payload["author"] = author
    if featured_media is not None:
        payload["featured_media"] = featured_media
    if comment_status is not None:
        payload["comment_status"] = comment_status
    if ping_status is not None:
        payload["ping_status"] = ping_status
    if template is not None:
        payload["template"] = template
    if password is not None:
        payload["password"] = password
    return await get_client().update_page(id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(
    tags={'basic', 'wordpress'}, annotations=ToolAnnotations(title="Delete Page By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
)
async def delete_page_by_id(
    id: int,
    ctx: Context = None
) -> dict[str, Any]:
    """Move a page to the trash.

    Permanent deletion is not supported. The user must empty the WordPress
    trash to delete the page permanently.

    Args:
        id: The unique ID of the page to delete.
    """
    await get_client().delete_page_by_id(id, get_user_token())
    return _moved_to_trash_response("page", id)


# =============================================================================
# Categories Tools
# =============================================================================

@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="List All Categories", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_categories(
    include_all_fields: bool = False,
    per_page: int = 10,
    page: int = 1,
    search: str = "",
    parent: int = 0,
    orderby: TaxonomyOrderby = "name",
    order: OrderDir = "asc",
    ctx: Context = None
) -> dict[str, Any]:
    """List all category records.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
        per_page: Maximum number of categories to return. (Default: 10)
        page: Page number for pagination.
        search: Search keyword.
        parent: Filter by parent category ID. 0 means no filter.
        orderby: id, include, name, slug, term_group, description, or count. (Default: name)
        order: asc or desc. (Default: asc)
    """
    data = await get_client().list_all_categories(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        per_page=per_page,
        page=page,
        search=search,
        parent=parent,
        orderby=orderby,
        order=order,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Get Category By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_category_by_id(
    id: int,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a single category by its ID.

    Args:
        id: The unique ID of the category.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_category_by_id(
        id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Create Category", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def create_category(
    name: str,
    slug: str,
    description: str = "",
    parent: int = 0,
    ctx: Context = None
) -> dict[str, Any]:
    """Create a new category.

    Args:
        name: Name of the new category.
        slug: URL-friendly slug.
        description: Category description.
        parent: Parent category ID for hierarchical categories. 0 means top-level category.
    """
    params = CreateCategoryParam(
        name=name, slug=slug, description=description, parent=parent,
    )
    return await get_client().create_category(
        params.model_dump(exclude_unset=True), get_user_token(),
        include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Update Category", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def update_category(
    id: int,
    name: str = None,
    slug: str = None,
    description: str = None,
    parent: int = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update an existing category.

    Args:
        id: The unique ID of the category to update.
        name: New name for the category.
        slug: New URL-friendly slug.
        description: New description.
        parent: New parent category ID. 0 means top-level category.
    """
    payload = {}
    if name is not None:
        payload["name"] = name
    if slug is not None:
        payload["slug"] = slug
    if description is not None:
        payload["description"] = description
    if parent is not None:
        payload["parent"] = parent
    return await get_client().update_category(id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Delete Category By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
)
async def delete_category_by_id(
    id: int,
    ctx: Context = None
) -> dict[str, Any]:
    """Delete a category by its ID.

    Note: Categories are deleted permanently — WordPress does not support
    trashing taxonomy terms.

    Args:
        id: The unique ID of the category to delete.
    """
    await get_client().delete_category_by_id(id, get_user_token())
    return _permanently_deleted_response("category", id)


# =============================================================================
# Tags Tools
# =============================================================================

@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="List All Tags", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_tags(
    include_all_fields: bool = False,
    per_page: int = 10,
    page: int = 1,
    search: str = "",
    orderby: TaxonomyOrderby = "name",
    order: OrderDir = "asc",
    ctx: Context = None
) -> dict[str, Any]:
    """List all tag records.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
        per_page: Maximum number of tags to return. (Default: 10)
        page: Page number for pagination.
        search: Search keyword.
        orderby: id, include, name, slug, term_group, description, or count. (Default: name)
        order: asc or desc. (Default: asc)
    """
    data = await get_client().list_all_tags(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        per_page=per_page,
        page=page,
        search=search,
        orderby=orderby,
        order=order,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Get Tag By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_tag_by_id(
    id: int,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a single tag by its ID.

    Args:
        id: The unique ID of the tag.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_tag_by_id(
        id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Create Tag", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def create_tag(
    name: str,
    slug: str,
    description: str = "",
    ctx: Context = None
) -> dict[str, Any]:
    """Create a new tag.

    Args:
        name: Name of the new tag.
        slug: URL-friendly slug.
        description: Tag description.
    """
    params = CreateTagParam(
        name=name, slug=slug, description=description,
    )
    return await get_client().create_tag(
        params.model_dump(exclude_unset=True), get_user_token(),
        include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Update Tag", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def update_tag(
    id: int,
    name: str = None,
    slug: str = None,
    description: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update an existing tag.

    Args:
        id: The unique ID of the tag to update.
        name: New name for the tag.
        slug: New URL-friendly slug.
        description: New description.
    """
    payload = {}
    if name is not None:
        payload["name"] = name
    if slug is not None:
        payload["slug"] = slug
    if description is not None:
        payload["description"] = description
    return await get_client().update_tag(id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Delete Tag By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
)
async def delete_tag_by_id(
    id: int,
    ctx: Context = None
) -> dict[str, Any]:
    """Delete a tag by its ID.

    Note: Tags are deleted permanently — WordPress does not support trashing
    taxonomy terms.

    Args:
        id: The unique ID of the tag to delete.
    """
    await get_client().delete_tag_by_id(id, get_user_token())
    return _permanently_deleted_response("tag", id)


# =============================================================================
# Comments Tools
# =============================================================================

@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="List All Comments", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_comments(
    include_all_fields: bool = False,
    status: str = "",
    per_page: int = 10,
    page: int = 1,
    search: str = "",
    post: int = 0,
    parent: int = 0,
    author: str = "",
    ctx: Context = None
) -> dict[str, Any]:
    """List all comment records.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
        status: approve, hold, spam, or trash.
        per_page: Maximum number of comments to return. (Default: 10)
        page: Page number for pagination.
        search: Search keyword.
        post: Filter by post ID.
        parent: Filter by parent comment ID.
        author: Filter by comment author user ID(s). Single ID or comma-separated IDs as a string.
    """
    data = await get_client().list_all_comments(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        status=status,
        per_page=per_page,
        page=page,
        search=search,
        post=post,
        parent=parent,
        author=author,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Get Comment By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_comment_by_id(
    id: int,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a single comment by its ID.

    Args:
        id: The unique ID of the comment.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_comment_by_id(
        id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Create Comment", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def create_comment(
    post: int,
    content: str,
    status: CommentStatus,
    parent: int = 0,
    author_name: str = "",
    author_url: str = "",
    ctx: Context = None
) -> dict[str, Any]:
    """Create a new comment.

    Args:
        post: The post ID to attach the comment to.
        content: Comment content text.
        status: approve, hold, spam, or trash.
        parent: Parent comment ID for threaded replies. 0 means top-level comment.
        author_name: Name of the comment author.
        author_url: URL of the comment author.
    """
    params = CreateCommentParam(
        post=post, content=content, status=status,
        parent=parent, author_name=author_name, author_url=author_url,
    )
    return await get_client().create_comment(
        params.model_dump(exclude_unset=True), get_user_token(),
        include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Update Comment", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def update_comment(
    id: int,
    content: str = None,
    status: Optional[CommentStatus] = None,
    author_name: str = None,
    author_url: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update an existing comment.

    Args:
        id: The unique ID of the comment to update.
        content: New content for the comment.
        status: approve, hold, spam, or trash.
        author_name: New author name.
        author_url: New author URL.
    """
    payload = {}
    if content is not None:
        payload["content"] = content
    if status is not None:
        payload["status"] = status
    if author_name is not None:
        payload["author_name"] = author_name
    if author_url is not None:
        payload["author_url"] = author_url
    return await get_client().update_comment(id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Delete Comment By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
)
async def delete_comment_by_id(
    id: int,
    ctx: Context = None
) -> dict[str, Any]:
    """Move a comment to the trash.

    Permanent deletion is not supported. The user must empty the WordPress
    trash to delete the comment permanently.

    Args:
        id: The unique ID of the comment to delete.
    """
    await get_client().delete_comment_by_id(id, get_user_token())
    return _moved_to_trash_response("comment", id)


# =============================================================================
# Users Tools
# =============================================================================

@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="List All Users", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_users(
    include_all_fields: bool = False,
    per_page: int = 10,
    page: int = 1,
    search: str = "",
    roles: str = "",
    orderby: UserOrderby = "name",
    order: OrderDir = "asc",
    ctx: Context = None
) -> dict[str, Any]:
    """List all user records.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
        per_page: Maximum number of users to return. (Default: 10)
        page: Page number for pagination.
        search: Search keyword.
        roles: administrator, editor, author, contributor, or subscriber.
        orderby: id, include, name, registered_date, slug, email, or url. (Default: name)
        order: asc or desc. (Default: asc)
    """
    data = await get_client().list_all_users(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        per_page=per_page,
        page=page,
        search=search,
        roles=roles,
        orderby=orderby,
        order=order,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Get User By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_user_by_id(
    id: int,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a single user by their ID.

    Args:
        id: The unique ID of the user.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_user_by_id(
        id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Get Current User", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_current_user(
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get the current authenticated user.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_current_user(
        get_user_token(), include_all_fields=include_all_fields
    )


# =============================================================================
# Navigation Tools
# =============================================================================

@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="List All Navigation", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_navigation(
    include_all_fields: bool = False,
    per_page: int = 10,
    page: int = 1,
    search: str = "",
    ctx: Context = None
) -> dict[str, Any]:
    """List all navigation menu records.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
        per_page: Maximum number of navigation menus to return. (Default: 10)
        page: Page number for pagination.
        search: Search keyword.
    """
    data = await get_client().list_all_navigation(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        per_page=per_page,
        page=page,
        search=search,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Get Navigation By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_navigation_by_id(
    id: int,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a single navigation menu by its ID.

    Args:
        id: The unique ID of the navigation menu.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_navigation_by_id(
        id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Create Navigation", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def create_navigation(
    title: str,
    status: CreateStatus,
    slug: str = "",
    content: str = "",
    template: str = "",
    ctx: Context = None
) -> dict[str, Any]:
    """Create a new navigation menu.

    Args:
        title: Title of the new navigation menu.
        status: publish, future, draft, pending, or private. New navigation menus cannot be created in the trash.
        slug: URL-friendly slug.
        content: Navigation content (menu items).
        template: Template file name. Empty string means default theme template.
    """
    params = CreateNavigationParam(
        title=title, status=status, slug=slug,
        content=content, template=template,
    )
    return await get_client().create_navigation(
        params.model_dump(exclude_unset=True), get_user_token(),
        include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Update Navigation", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def update_navigation(
    id: int,
    title: str = None,
    status: Optional[CreateStatus] = None,
    slug: str = None,
    content: str = None,
    template: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update an existing navigation menu.

    Args:
        id: The unique ID of the navigation menu to update.
        title: New title.
        status: publish, future, draft, pending, or private. Use delete_navigation_by_id to move it to the trash.
        slug: New URL-friendly slug.
        content: New navigation content.
        template: New template file name. Empty string means default theme template.
    """
    payload = {}
    if title is not None:
        payload["title"] = title
    if status is not None:
        payload["status"] = status
    if slug is not None:
        payload["slug"] = slug
    if content is not None:
        payload["content"] = content
    if template is not None:
        payload["template"] = template
    return await get_client().update_navigation(id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE)


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Delete Navigation By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
)
async def delete_navigation_by_id(
    id: int,
    ctx: Context = None
) -> dict[str, Any]:
    """Move a navigation menu to the trash.

    Permanent deletion is not supported. The user must empty the WordPress
    trash to delete the navigation menu permanently.

    Args:
        id: The unique ID of the navigation menu to delete.
    """
    await get_client().delete_navigation_by_id(id, get_user_token())
    return _moved_to_trash_response("navigation menu", id)


# =============================================================================
# Blocks Tools
# =============================================================================

@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="List All Blocks", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_blocks(
    include_all_fields: bool = False,
    status: str = "",
    per_page: int = 10,
    page: int = 1,
    search: str = "",
    ctx: Context = None
) -> dict[str, Any]:
    """List all block records.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
        status: publish, future, draft, pending, private, or trash.
        per_page: Maximum number of blocks to return. (Default: 10)
        page: Page number for pagination.
        search: Search keyword.
    """
    data = await get_client().list_all_blocks(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        status=status,
        per_page=per_page,
        page=page,
        search=search,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Get Block By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_block_by_id(
    id: int,
    include_all_fields: bool = False,
    ctx: Context = None
) -> dict[str, Any]:
    """Get a single block by its ID.

    Args:
        id: The unique ID of the block.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_block_by_id(
        id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Create Block", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def create_block(
    title: str,
    content: str,
    status: CreateStatus,
    slug: str = "",
    template: str = "",
    ctx: Context = None
) -> dict[str, Any]:
    """Create a new block.

    Args:
        title: Title of the new block.
        content: Block content.
        status: publish, future, draft, pending, or private. New blocks cannot be created in the trash.
        slug: URL-friendly slug.
        template: Template file name. Empty string means default theme template.
    """
    params = CreateBlockParam(
        title=title, content=content, status=status,
        slug=slug, template=template,
    )
    return await get_client().create_block(
        params.model_dump(exclude_unset=True), get_user_token(),
        include_all_fields=ALLOW_ALL_AGGREGATE,
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Update Block", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def update_block(
    id: int,
    title: str = None,
    content: str = None,
    status: Optional[CreateStatus] = None,
    slug: str = None,
    template: str = None,
    ctx: Context = None
) -> dict[str, Any]:
    """Update an existing block.

    Args:
        id: The unique ID of the block to update.
        title: New title.
        content: New block content.
        status: publish, future, draft, pending, or private. Use delete_block_by_id to move it to the trash.
        slug: New URL-friendly slug.
        template: New template file name. Empty string means default theme template.
    """
    payload = {}
    if title is not None:
        payload["title"] = title
    if content is not None:
        payload["content"] = content
    if status is not None:
        payload["status"] = status
    if slug is not None:
        payload["slug"] = slug
    if template is not None:
        payload["template"] = template
    return await get_client().update_block(
        id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE,
    )


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Delete Block By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
)
async def delete_block_by_id(
    id: int,
    ctx: Context = None
) -> dict[str, Any]:
    """Move a block to the trash.

    Permanent deletion is not supported. The user must empty the WordPress
    trash to delete the block permanently.

    Args:
        id: The unique ID of the block to delete.
    """
    await get_client().delete_block_by_id(id, get_user_token())
    return _moved_to_trash_response("block", id)


# =============================================================================
# Meta Tools
# =============================================================================

@mcp.tool(
    tags={'advanced', 'wordpress'}, annotations=ToolAnnotations(title="List All Taxonomies", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_taxonomies(
    ctx: Context = None
) -> dict[str, Any]:
    """List all registered taxonomies (category, post_tag, nav_menu, wp_pattern, etc.)."""
    return await get_client().list_all_taxonomies(get_user_token())


@mcp.tool(
    tags={'advanced', 'wordpress'}, annotations=ToolAnnotations(title="Get Taxonomy By Name", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_taxonomy_by_name(
    name: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Get details of a specific taxonomy by its name.

    Args:
        name: The taxonomy name. Common values: category, post_tag, nav_menu, wp_pattern.
    """
    return await get_client().get_taxonomy_by_name(name, get_user_token())


@mcp.tool(
    tags={'advanced', 'wordpress'}, annotations=ToolAnnotations(title="List All Post Types", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_post_types(
    ctx: Context = None
) -> dict[str, Any]:
    """List all registered post types (post, page, attachment, wp_block, wp_navigation, etc.)."""
    return await get_client().list_all_post_types(get_user_token())


@mcp.tool(
    tags={'advanced', 'wordpress'}, annotations=ToolAnnotations(title="Get Post Type By Name", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_post_type_by_name(
    type: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Get details of a specific post type.

    Args:
        type: The post type name. Common values: post, page, attachment, wp_block, wp_navigation.
    """
    return await get_client().get_post_type_by_name(type, get_user_token())


@mcp.tool(
    tags={'advanced', 'wordpress'}, annotations=ToolAnnotations(title="List All Post Statuses", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_post_statuses(
    ctx: Context = None
) -> dict[str, Any]:
    """List all registered post statuses (publish, future, draft, pending, private, trash, auto-draft, inherit)."""
    return await get_client().list_all_post_statuses(get_user_token())


@mcp.tool(
    tags={'advanced', 'wordpress'}, annotations=ToolAnnotations(title="Get Post Status By Slug", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_post_status_by_slug(
    status: str,
    ctx: Context = None
) -> dict[str, Any]:
    """Get details of a specific post status.

    Args:
        status: The status slug. Common values: publish, future, draft, pending, private, trash.
    """
    return await get_client().get_post_status_by_slug(status, get_user_token())


@mcp.tool(
    tags={'primary', 'wordpress'}, annotations=ToolAnnotations(title="Search Content", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def search_content(
    query: str,
    search_type: SearchType = "post",
    per_page: int = 10,
    page: int = 1,
    ctx: Context = None
) -> dict[str, Any]:
    """Search across WordPress content.

    Args:
        query: Search keyword or phrase.
        search_type: post, page, post_tag, category, attachment, wp_block, or wp_navigation. (Default: post)
        per_page: Maximum number of results. (Default: 10)
        page: Page number for pagination.
    """
    data = await get_client().search_content(
        query, get_user_token(), search_type=search_type,
        per_page=per_page, page=page,
    )
    return {"results": json_to_toon(data)}


@mcp.tool(
    tags={'advanced', 'wordpress'}, annotations=ToolAnnotations(title="Get Server Status", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_server_status(
    ctx: Context = None
) -> dict[str, Any]:
    """Check connectivity to the WordPress backend API."""
    import httpx
    client = get_client()
    try:
        async with httpx.AsyncClient(timeout=5.0) as http_client:
            response = await http_client.get(
                f"{client.base_url}/index.php?rest_route=/wp/v2",
                headers={"Authorization": f"Basic {get_user_token()}"}
            )
            return {"status": "connected", "backend_response": response.status_code}
    except Exception as e:
        return {"status": "disconnected", "error": str(e)}


# =============================================================================
# Entry Point
# =============================================================================

def main():
    if not os.getenv("WORDPRESS_BASE_URL"):
        print("ERROR: WORDPRESS_BASE_URL environment variable is required", file=sys.stderr)
        print("Example: export WORDPRESS_BASE_URL=http://wordpress-web:80", file=sys.stderr)
        sys.exit(1)

    port_env = os.getenv("MCP_SERVER_PORT")
    if not port_env:
        print("ERROR: MCP_SERVER_PORT environment variable is required", file=sys.stderr)
        print("Example: export MCP_SERVER_PORT=6016", file=sys.stderr)
        sys.exit(1)

    host = "0.0.0.0"
    port = int(port_env)
    path = "/mcp"
    if IS_STATEFUL:
        app = mcp.http_app(path=path)
    else:
        app = mcp.http_app(path=path, stateless_http=True)
    app = AuthMiddleware(app)
    print(f"Starting WordPress MCP server on http://{host}:{port}{path}")
    import uvicorn
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
