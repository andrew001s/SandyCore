from pydantic import BaseModel
from typing import Literal


class MessageModel(BaseModel):
    message: str
    event: Literal["follow","subscribe","sub_gift","cheer","raid","channel_point_reward"] | None = None
    source: Literal["microphone", "chat", "autonomous"] | None = None
