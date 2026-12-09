from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql+asyncpg://rpg:rpg@localhost:5432/rpgsummary"
    REDIS_URL: str = "redis://localhost:6379/0"
    CELERY_BROKER_URL: str = "redis://localhost:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/2"

    UPLOAD_DIR: str = "./data/uploads"
    MAX_AUDIO_SIZE_MB: int = 2048

    TRANSCRIBE_MODEL: str = "CohereLabs/cohere-transcribe-2.0-nano"
    TRANSCRIBE_DEVICE: str = "auto"  # "auto", "cuda" or "cpu"
    TRANSCRIBE_DTYPE: str | None = None  # None = fp16 on cuda / fp32 on cpu
    TRANSCRIBE_LANGUAGE: str = "pt"  # ISO-639-1 code, or "auto" for detection
    TRANSCRIBE_NUM_BEAMS: int = 1  # word timestamps require greedy decoding
    TRANSCRIPT_MODE: str = "verbatim"  # "verbatim" or "clean"
    TRANSCRIBE_MAX_CHUNK_SECONDS: int = 300  # split longer audio before the model (VRAM bound)
    TRANSCRIBE_VAD: bool = True  # Silero VAD: skip silent chunks, trim silence edges
    TRANSCRIBE_VAD_THRESHOLD: float = 0.5
    TRANSCRIBE_VAD_MIN_SILENCE_MS: int = 500
    TRANSCRIBE_VAD_SPEECH_PAD_MS: int = 150

    LLM_API_BASE_URL: str = ""
    LLM_API_KEY: str = ""
    LLM_MODEL: str = ""
    LLM_MAX_TOKENS: int = 4096
    LLM_TEMPERATURE: float = 0.3

    CORS_ORIGINS: str = "http://localhost:3000"

    model_config = SettingsConfigDict(env_file=".env")


settings = Settings()
