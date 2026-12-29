from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql+asyncpg://rpg:rpg@localhost:5432/rpgsummary"
    REDIS_URL: str = "redis://localhost:6379/0"
    CELERY_BROKER_URL: str = "redis://localhost:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/2"

    UPLOAD_DIR: str = "./data/uploads"
    MAX_AUDIO_SIZE_MB: int = 2048

    # Transcription engine: tinyasr (Rust INT4, CPU-only, direct C API binding)
    TINYASR_LIB_PATH: str = "./vendor/tinyasr/libtinyasr.so"
    TINYASR_MODEL_PATH: str = "./vendor/tinyasr/en-es-it-pt.tzf"  # en/es/it/pt recognizer
    TINYASR_VAD_PATH: str = "./vendor/tinyasr/silero_vad.onnx"  # Silero VAD v5/v6
    TINYASR_PARA_PATH: str | None = "./vendor/tinyasr/tinypar.tpar"  # paragraph model (optional)
    TINYASR_BEAM: int = 0  # 0 = library default (4); 1 = greedy/fastest
    TINYASR_THREADS: int = 0  # 0 = all CPU cores
    TINYASR_PUSH_SECONDS: float = 30.0  # PCM block size streamed into the engine
    TRANSCRIBE_LANGUAGE: str = "pt"  # ISO-639-1 code; 'auto' is NOT supported by tinyasr

    LLM_API_BASE_URL: str = ""
    LLM_API_KEY: str = ""
    LLM_MODEL: str = ""
    LLM_MAX_TOKENS: int = 4096
    LLM_TEMPERATURE: float = 0.3

    CORS_ORIGINS: str = "http://localhost:3000"

    model_config = SettingsConfigDict(env_file=".env")


settings = Settings()
