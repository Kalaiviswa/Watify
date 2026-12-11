"""Request and response schemas. Kept separate from SQLModel table classes
so the wire shapes can evolve independently of the ORM.
"""

from pydantic import BaseModel, Field

from app.timeutil import UtcDatetime


class FriendGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class FriendGroupUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class ContactCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    phone: str = Field(min_length=1, max_length=40)


class ContactRead(BaseModel):
    id: int
    group_id: int
    name: str
    phone_e164: str
    created_at: UtcDatetime


class FriendGroupRead(BaseModel):
    id: int
    name: str
    created_at: UtcDatetime
    contact_count: int


class FriendGroupDetail(BaseModel):
    id: int
    name: str
    created_at: UtcDatetime
    contacts: list[ContactRead]


class ApiError(BaseModel):
    error: str
    detail: str | None = None
    max: int | None = None


class BulkContactsRequest(BaseModel):
    contacts: list[ContactCreate] = Field(min_length=1, max_length=20)


class BulkRejectedReason(BaseModel):
    index: int
    reason: str


class BulkContactsResponse(BaseModel):
    inserted: list[ContactRead]
    skipped: list[ContactRead]
