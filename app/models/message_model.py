from pydantic import BaseModel
from typing import Literal


class MessageModel(BaseModel):
    message: str
    source: Literal["microphone", "chat"] | None = None
