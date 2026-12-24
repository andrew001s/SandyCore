from typing import Annotated, Literal, Optional

from pydantic import BaseModel, Field


class EdgeTtsProfileModel(BaseModel):
    model_config = {"extra": "forbid"}

    voice: str = Field(max_length=256)
    rate: str = Field(default="+0%", max_length=16)
    pitch: str = Field(default="+0Hz", max_length=16)


class CharacterProfileModel(BaseModel):
    model_config = {"extra": "forbid"}

    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=28)
    persona_profile: Optional[dict] = None
    tts_provider: Literal["edge_tts", "local_tts", "fish_audio"]
    voice_id: Optional[str] = Field(default=None, max_length=512)
    language: Optional[str] = Field(default=None, max_length=32)
    edge_tts: Optional[EdgeTtsProfileModel] = None
    local_tts_voice: Optional[str] = Field(default=None, max_length=128)


class VrmIdlePresetSettingsModel(BaseModel):
    model_config = {"extra": "forbid"}

    breathAmount: float = Field(ge=0, le=2, allow_inf_nan=False)
    swayAmount: float = Field(ge=0, le=2, allow_inf_nan=False)
    speed: float = Field(ge=0.25, le=2, allow_inf_nan=False)


class VrmIdlePresetModel(BaseModel):
    model_config = {"extra": "forbid"}

    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=28)
    settings: VrmIdlePresetSettingsModel


class VrmSceneModel(BaseModel):
    model_config = {"extra": "forbid"}

    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=28)
    background: dict
    idle: dict
    camera: Optional[dict] = None


class AutonomyOptions(BaseModel):
    silence: int = Field(default=90,ge=15,le=600)
    interval: int = Field(default=5,ge=1,le=30)
    limit: int = Field(default=1,ge=1,le=3)
    initiative: bool = True
    idle: bool = True
    history: bool = True
    pending: bool = True
    new_topics: bool = True
    events: bool = False
    triggers: list[Literal["follow","subscribe","sub_gift","raid","cheer","channel_point_reward"]] = Field(default_factory=list,max_length=6)


class SmartChatModel(BaseModel):
    autonomy: bool = False
    options: Optional[AutonomyOptions] = None
    frequency: int = Field(default=50, ge=0, le=100)
    cooldown: int = Field(default=5, ge=0, le=60)
    deduplicate: bool = True
    mentions: bool = True


class MemoryOptions(BaseModel):
    enabled: bool = False
    creator: bool = True
    viewer: bool = True
    event: bool = True
    pending: bool = True


class SocialRule(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    enabled: bool = True
    cooldown: int = Field(default=10, ge=5, le=600)
    prompt: str = Field(default="", max_length=2000)


class ShareRule(SocialRule):
    cooldown: int = Field(default=15, ge=5, le=600)


class LikeRule(SocialRule):
    cooldown: int = Field(default=60, ge=10, le=600)
    milestone: int = Field(default=1000, ge=100, le=100000)


class SocialSettings(BaseModel):
    model_config = {"extra": "forbid"}
    follow: SocialRule = SocialRule()
    share: ShareRule = ShareRule()
    like: LikeRule = LikeRule()


class ClientSettingsModel(BaseModel):
    tiktok_social: Optional[SocialSettings] = None
    long_memory: Optional[MemoryOptions] = None
    twitch_channel: Optional[str] = None
    gemini_api_key: Optional[str] = None
    gemini_model: Optional[str] = None
    twitch_bot_account: Optional[str] = None
    youtube_bot_account: Optional[str] = None
    ai_provider: Optional[str] = None
    openrouter_api_key: Optional[str] = None
    openrouter_model: Optional[str] = None
    stt_provider: Optional[str] = None
    tts_provider: Optional[str] = None
    azure_speech_key: Optional[str] = None
    azure_region: Optional[str] = None
    language: Optional[str] = None
    fish_audio_key: Optional[str] = None
    voice_id: Optional[str] = None
    youtube_channel_id: Optional[str] = None
    youtube_channel_title: Optional[str] = None
    youtube_broadcast_id: Optional[str] = None
    youtube_live_chat_id: Optional[str] = None
    persona_profile: Optional[dict] = None
    character_profiles: Optional[list[CharacterProfileModel]] = Field(
        default=None, max_length=50
    )
    vrm_idle_presets: Optional[list[VrmIdlePresetModel]] = Field(default=None, max_length=50)
    vrm_scenes: Optional[list[VrmSceneModel]] = Field(default=None, max_length=50)
    prompt_overrides: Optional[dict] = None
    feature_flags: Optional[dict] = None
    custom_banned_words: Optional[list[str]] = None
    custom_banned_symbols: Optional[list[str]] = None
    custom_banned_links: Optional[list[str]] = None
    service_mode: Optional[str] = None
    chunk_size: Optional[int] = None
    chat_trigger_mode: Optional[Literal["batch", "command", "smart"]] = None
    smart_chat: Optional[SmartChatModel] = None
    chat_command: Optional[str] = Field(default=None, max_length=32)
    onboarding_completed: Optional[bool] = None
    conversation_memory_enabled: Optional[bool] = None
    vrm_trigger_rules: Optional[list[dict]] = None
    automatic_reaction_mappings: Optional[dict[str, str]] = None
    automatic_reaction_scope: Optional[Literal["pngtuber", "live2d", "vrm", "vtubestudio"]] = None
    expression_hotkeys: Optional[dict[Annotated[str, Field(max_length=512)], Annotated[str, Field(max_length=80)]]] = Field(default=None, max_length=256)
    expression_intensities: Optional[dict[Annotated[str, Field(max_length=512)], Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]]] = Field(default=None, max_length=256)
