"""运行时配置。

所有配置走环境变量 / .env；ADMIN_TOKEN 缺失时自动生成并写回 .env。
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv, set_key

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"

load_dotenv(ENV_FILE)


def _ensure_admin_token() -> str:
    token = (os.getenv("ADMIN_TOKEN") or "").strip()
    if token:
        return token
    token = secrets.token_urlsafe(24)
    ENV_FILE.touch(exist_ok=True)
    set_key(str(ENV_FILE), "ADMIN_TOKEN", token, quote_mode="never")
    os.environ["ADMIN_TOKEN"] = token
    return token


def _csv(name: str, default: str) -> tuple[str, ...]:
    raw = os.getenv(name, default)
    return tuple(item.strip() for item in raw.split(",") if item.strip())


@dataclass(frozen=True)
class Settings:
    # 服务
    host: str = field(default_factory=lambda: os.getenv("QB_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.getenv("QB_PORT", "3001")))
    admin_token: str = field(default_factory=_ensure_admin_token)
    db_path: Path = field(default_factory=lambda: Path(os.getenv("QB_DB") or ROOT / "data" / "qqbot.db"))

    # OneBot 网关（NapCat）
    ws_path: str = field(default_factory=lambda: os.getenv("OB_WS_PATH", "/onebot/v11/ws"))
    ob_http_base: str | None = field(
        default_factory=lambda: (os.getenv("OB_HTTP_BASE") or "").strip().rstrip("/") or None
    )
    ob_token: str | None = field(default_factory=lambda: (os.getenv("OB_ACCESS_TOKEN") or "").strip() or None)
    ob_self_id: int = field(default_factory=lambda: int(os.getenv("QB_SELF_ID") or 0))
    call_timeout: float = field(default_factory=lambda: float(os.getenv("QB_CALL_TIMEOUT", "15")))

    # QQ 空间 sidecar
    qzone_base: str = field(
        default_factory=lambda: (os.getenv("QZONE_BASE") or "http://127.0.0.1:5700").rstrip("/")
    )
    qzone_token: str | None = field(
        default_factory=lambda: (os.getenv("QZONE_ACCESS_TOKEN") or "").strip() or None
    )

    # 资源
    sticker_dir: Path = field(default_factory=lambda: ROOT / "assets" / "stickers")
    # 表情包库：收到好友表情包自己判断收不收，聊天时偶尔发出去
    sticker_enabled: bool = field(default_factory=lambda: os.getenv("STICKER_ENABLED", "1") not in ("0", "false", "False"))
    sticker_max: int = field(default_factory=lambda: int(os.getenv("STICKER_MAX", "120")))
    sticker_judge_temperature: float = field(default_factory=lambda: float(os.getenv("STICKER_JUDGE_TEMPERATURE", "0.6")))
    sticker_send_probability: float = field(default_factory=lambda: float(os.getenv("STICKER_SEND_PROBABILITY", "0.3")))
    sticker_send_daily_max: int = field(default_factory=lambda: int(os.getenv("STICKER_SEND_DAILY_MAX", "12")))
    sticker_send_cooldown: int = field(default_factory=lambda: int(os.getenv("STICKER_SEND_COOLDOWN", "900")))
    assets_dir: Path = field(default_factory=lambda: ROOT / "assets")
    inbox_dir: Path = field(default_factory=lambda: ROOT / "data" / "inbox")
    diary_dir: Path = field(default_factory=lambda: ROOT / "data" / "diary")

    # 多角色卡
    personas_dir: Path = field(default_factory=lambda: ROOT / "assets" / "personas")
    friends_file: Path = field(
        default_factory=lambda: Path(os.getenv("FRIENDS_FILE") or (ROOT / "assets" / "friends.json"))
    )
    persona_default: str = field(default_factory=lambda: (os.getenv("PERSONA_DEFAULT") or "").strip())

    # 对话大脑（DeepSeek，OpenAI 兼容接口）
    deepseek_api_key: str = field(default_factory=lambda: (os.getenv("DEEPSEEK_API_KEY") or "").strip())
    deepseek_base: str = field(
        default_factory=lambda: (os.getenv("DEEPSEEK_BASE") or "https://api.deepseek.com").rstrip("/")
    )
    deepseek_model: str = field(default_factory=lambda: (os.getenv("DEEPSEEK_MODEL") or "deepseek-flash").strip())
    deepseek_fallback_model: str = field(
        default_factory=lambda: (os.getenv("DEEPSEEK_FALLBACK_MODEL") or "deepseek-chat").strip()
    )
    background_model: str = field(
        default_factory=lambda: (os.getenv("BACKGROUND_MODEL") or "deepseek-flash").strip()
    )
    brain_timeout: float = field(default_factory=lambda: float(os.getenv("QB_BRAIN_TIMEOUT", "60")))
    brain_max_concurrency: int = field(default_factory=lambda: int(os.getenv("BRAIN_MAX_CONCURRENCY", "4")))
    brain_queue_timeout: float = field(default_factory=lambda: float(os.getenv("BRAIN_QUEUE_TIMEOUT", "30")))
    brain_presence_penalty: float = field(default_factory=lambda: float(os.getenv("BRAIN_PRESENCE_PENALTY", "0.4")))
    brain_frequency_penalty: float = field(default_factory=lambda: float(os.getenv("BRAIN_FREQUENCY_PENALTY", "0.3")))
    # 模型空返回是常态（尤其推理档）：同模型先重试一次，连续失败就临时降级到备选模型
    brain_empty_retries: int = field(default_factory=lambda: int(os.getenv("BRAIN_EMPTY_RETRIES", "1")))
    brain_empty_retry_delay: float = field(default_factory=lambda: float(os.getenv("BRAIN_EMPTY_RETRY_DELAY", "0.8")))
    brain_empty_cooldown: float = field(default_factory=lambda: float(os.getenv("BRAIN_EMPTY_COOLDOWN", "900")))
    brain_balance_cooldown: float = field(
        default_factory=lambda: float(os.getenv("BRAIN_BALANCE_COOLDOWN", "600"))
    )
    # 余额巡检：低于预警线就私聊 owner；0 关闭
    balance_alert_threshold: float = field(
        default_factory=lambda: float(os.getenv("BALANCE_ALERT_THRESHOLD", "5"))
    )
    balance_check_seconds: float = field(
        default_factory=lambda: float(os.getenv("BALANCE_CHECK_SECONDS", "21600"))
    )

    # 识图（图片 / 表情包）
    vision_enabled: bool = field(default_factory=lambda: os.getenv("VISION_ENABLED", "1") == "1")
    vision_model: str = field(default_factory=lambda: (os.getenv("VISION_MODEL") or "deepseek-chat").strip())
    vision_timeout: float = field(default_factory=lambda: float(os.getenv("VISION_TIMEOUT", "30")))
    vision_max_bytes: int = field(default_factory=lambda: int(os.getenv("VISION_MAX_BYTES", str(8 * 1024 * 1024))))
    vision_ocr_enabled: bool = field(default_factory=lambda: os.getenv("VISION_OCR_ENABLED", "1") == "1")

    # 语音识别（SILK → SenseVoice）
    asr_enabled: bool = field(default_factory=lambda: os.getenv("ASR_ENABLED", "1") == "1")
    asr_engine: str = field(default_factory=lambda: (os.getenv("ASR_ENGINE") or "sensevoice").strip().lower())
    asr_language: str = field(default_factory=lambda: (os.getenv("ASR_LANGUAGE") or "zh").strip())
    asr_model_dir: str = field(default_factory=lambda: (os.getenv("ASR_MODEL_DIR") or str(ROOT / "models" / "sense-voice")).strip())
    asr_paraformer_dir: str = field(default_factory=lambda: (os.getenv("ASR_PARAFORMER_DIR") or str(ROOT / "models" / "paraformer-zh")).strip())
    asr_silk_exe: str = field(default_factory=lambda: (os.getenv("ASR_SILK_EXE") or str(ROOT / "tools" / "silk" / "silk_v3_decoder.exe")).strip())
    asr_threads: int = field(default_factory=lambda: int(os.getenv("ASR_THREADS", "2")))
    asr_timeout: float = field(default_factory=lambda: float(os.getenv("ASR_TIMEOUT", "30")))
    asr_max_bytes: int = field(default_factory=lambda: int(os.getenv("ASR_MAX_BYTES", str(10 * 1024 * 1024))))
    asr_chunk_seconds: float = field(default_factory=lambda: float(os.getenv("ASR_CHUNK_SECONDS", "30")))
    asr_fallback: str = field(default_factory=lambda: (os.getenv("ASR_FALLBACK") or "paraformer").strip().lower())
    asr_cache: bool = field(default_factory=lambda: os.getenv("ASR_CACHE", "1") == "1")
    asr_emotion_hint: bool = field(default_factory=lambda: os.getenv("ASR_EMOTION_HINT", "1") == "1")
    voice_dir: str = field(default_factory=lambda: (os.getenv("VOICE_DIR") or str(ROOT / "data" / "voice")).strip())

    # 社交线（刷好友空间）
    social_enabled: bool = field(default_factory=lambda: os.getenv("SOCIAL_ENABLED", "1") == "1")
    social_browse_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("SOCIAL_BROWSE_INTERVAL_SECONDS", "5400"))
    )
    social_browse_daily_max: int = field(default_factory=lambda: int(os.getenv("SOCIAL_BROWSE_DAILY_MAX", "6")))
    social_browse_probability: float = field(
        default_factory=lambda: float(os.getenv("SOCIAL_BROWSE_PROBABILITY", "0.35"))
    )
    social_window_start: int = field(default_factory=lambda: int(os.getenv("SOCIAL_WINDOW_START", "9")))
    social_window_end: int = field(default_factory=lambda: int(os.getenv("SOCIAL_WINDOW_END", "23")))
    social_num: int = field(default_factory=lambda: int(os.getenv("SOCIAL_NUM", "8")))
    owner_uid: int = field(default_factory=lambda: int(os.getenv("OWNER_UID", "0")))
    social_judge_enabled: bool = field(default_factory=lambda: os.getenv("SOCIAL_JUDGE_ENABLED", "1") == "1")
    social_judge_min_interest: float = field(
        default_factory=lambda: float(os.getenv("SOCIAL_JUDGE_MIN_INTEREST", "0.5"))
    )
    social_auto_like_probability: float = field(
        default_factory=lambda: float(os.getenv("SOCIAL_AUTO_LIKE_PROBABILITY", "0.4"))
    )
    social_auto_comment_probability: float = field(
        default_factory=lambda: float(os.getenv("SOCIAL_AUTO_COMMENT_PROBABILITY", "0.12"))
    )
    social_chat_cooldown_seconds: int = field(
        default_factory=lambda: int(os.getenv("SOCIAL_CHAT_COOLDOWN_SECONDS", "120"))
    )

    # 实时自动回复
    autoreply_enabled: bool = field(default_factory=lambda: os.getenv("AUTO_REPLY_ENABLED", "1") == "1")
    autoreply_allowlist: tuple[str, ...] = field(default_factory=lambda: _csv("AUTO_REPLY_ALLOWLIST", ""))
    autoreply_gap: float = field(default_factory=lambda: float(os.getenv("AUTO_REPLY_GAP", "2.5")))
    autoreply_think_min: float = field(
        default_factory=lambda: float(os.getenv("AUTO_REPLY_THINK_MIN", "2.0"))
    )
    autoreply_think_max: float = field(
        default_factory=lambda: float(os.getenv("AUTO_REPLY_THINK_MAX", "3.0"))
    )
    autoreply_history: int = field(default_factory=lambda: int(os.getenv("AUTO_REPLY_HISTORY", "80")))
    autoreply_stale: float = field(default_factory=lambda: float(os.getenv("AUTO_REPLY_STALE", "90")))

    # 回复形态：允许她自己分条发、说完再补一句
    reply_multi: bool = field(default_factory=lambda: os.getenv("REPLY_MULTI", "1") == "1")
    reply_multi_max: int = field(default_factory=lambda: int(os.getenv("REPLY_MULTI_MAX", "0")))
    reply_quote_enabled: bool = field(default_factory=lambda: os.getenv("REPLY_QUOTE_ENABLED", "1") == "1")
    reply_bubble_delay_min: float = field(
        default_factory=lambda: float(os.getenv("REPLY_BUBBLE_DELAY_MIN", "0.5"))
    )
    reply_bubble_delay_max: float = field(
        default_factory=lambda: float(os.getenv("REPLY_BUBBLE_DELAY_MAX", "1.6"))
    )
    followup_enabled: bool = field(default_factory=lambda: os.getenv("FOLLOWUP_ENABLED", "1") == "1")
    followup_probability: float = field(default_factory=lambda: float(os.getenv("FOLLOWUP_PROBABILITY", "0.3")))
    followup_delay_min: float = field(default_factory=lambda: float(os.getenv("FOLLOWUP_DELAY_MIN", "25")))
    followup_delay_max: float = field(default_factory=lambda: float(os.getenv("FOLLOWUP_DELAY_MAX", "90")))

    # 长期记忆 / 情绪 / 生活线（自主意识）
    memory_recall_k: int = field(default_factory=lambda: int(os.getenv("MEMORY_RECALL_K", "8")))
    memory_embedding_enabled: bool = field(
        default_factory=lambda: os.getenv("MEMORY_EMBEDDING_ENABLED", "1") == "1"
    )
    embedding_model: str = field(
        default_factory=lambda: os.getenv("EMBEDDING_MODEL", "qwen3.7-text-embedding")
    )
    embedding_dim: int = field(default_factory=lambda: int(os.getenv("EMBEDDING_DIM", "1024")))
    embedding_api_key: str = field(default_factory=lambda: os.getenv("EMBEDDING_API_KEY", ""))
    embedding_base: str = field(
        default_factory=lambda: os.getenv(
            "EMBEDDING_BASE", "https://dashscope.aliyuncs.com/compatible-mode/v1"
        )
    )
    embedding_timeout: float = field(default_factory=lambda: float(os.getenv("EMBEDDING_TIMEOUT", "30")))
    memory_embed_batch: int = field(default_factory=lambda: int(os.getenv("MEMORY_EMBED_BATCH", "8")))
    memory_vector_k: int = field(default_factory=lambda: int(os.getenv("MEMORY_VECTOR_K", "12")))
    world_state_enabled: bool = field(
        default_factory=lambda: os.getenv("WORLD_STATE_ENABLED", "1") == "1"
    )
    world_state_default_ttl: float = field(
        default_factory=lambda: float(os.getenv("WORLD_STATE_DEFAULT_TTL", "7200"))
    )
    world_state_prop_ttl: float = field(
        default_factory=lambda: float(os.getenv("WORLD_STATE_PROP_TTL", "21600"))
    )
    friend_profile_enabled: bool = field(
        default_factory=lambda: os.getenv("FRIEND_PROFILE_ENABLED", "1") == "1"
    )
    friend_profile_days: int = field(default_factory=lambda: int(os.getenv("FRIEND_PROFILE_DAYS", "7")))
    friend_profile_recent_days: int = field(
        default_factory=lambda: int(os.getenv("FRIEND_PROFILE_RECENT_DAYS", "3"))
    )
    friend_profile_min_samples: int = field(
        default_factory=lambda: int(os.getenv("FRIEND_PROFILE_MIN_SAMPLES", "100"))
    )
    friend_profile_refresh_hours: float = field(
        default_factory=lambda: float(os.getenv("FRIEND_PROFILE_REFRESH_HOURS", "6"))
    )
    memory_event_vector_k: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_EVENT_VECTOR_K", "4"))
    )
    memory_hygiene_enabled: bool = field(
        default_factory=lambda: os.getenv("MEMORY_HYGIENE_ENABLED", "1") == "1"
    )
    memory_hygiene_dry_run: bool = field(
        default_factory=lambda: os.getenv("MEMORY_HYGIENE_DRY_RUN", "1") == "1"
    )
    memory_dedupe_threshold: float = field(
        default_factory=lambda: float(os.getenv("MEMORY_DEDUPE_THRESHOLD", "0.90"))
    )
    memory_archive_days: int = field(default_factory=lambda: int(os.getenv("MEMORY_ARCHIVE_DAYS", "180")))
    memory_memo_enabled: bool = field(
        default_factory=lambda: os.getenv("MEMORY_MEMO_ENABLED", "1") == "1"
    )
    memory_memo_min_msgs: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_MEMO_MIN_MSGS", "6"))
    )
    memory_memo_min_seconds: float = field(
        default_factory=lambda: float(os.getenv("MEMORY_MEMO_MIN_SECONDS", "180"))
    )
    memory_memo_max_msgs: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_MEMO_MAX_MSGS", "120"))
    )
    memory_memo_max_chars: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_MEMO_MAX_CHARS", "1200"))
    )
    memory_memo_batch: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_MEMO_BATCH", "60"))
    )
    memory_events_k: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_EVENTS_K", "8"))
    )
    memory_days_k: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_DAYS_K", "3"))
    )
    memory_notes_k: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_NOTES_K", "3"))
    )
    # 夜间巩固：把当天的情节碎片重组成几张「真的记得的」情节卡
    memory_episodes_enabled: bool = field(
        default_factory=lambda: os.getenv("MEMORY_EPISODES_ENABLED", "1") == "1"
    )
    memory_episodes_k: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_EPISODES_K", "6"))
    )
    memory_episodes_days: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_EPISODES_DAYS", "7"))
    )
    memory_episode_min_events: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_EPISODE_MIN_EVENTS", "3"))
    )
    memory_episode_max_cards: int = field(
        default_factory=lambda: int(os.getenv("MEMORY_EPISODE_MAX_CARDS", "8"))
    )
    # 夜间自省：她只读翻自己的工程，出一份复盘提案并发消息给 owner
    # ------------------------------------------------------------ 可用性（P2）
    availability_enabled: bool = field(
        default_factory=lambda: os.getenv("AVAILABILITY_ENABLED", "1") == "1"
    )
    availability_busy_max_seconds: float = field(
        default_factory=lambda: float(os.getenv("AVAILABILITY_BUSY_MAX_SECONDS", "600"))
    )
    availability_low_max_seconds: float = field(
        default_factory=lambda: float(os.getenv("AVAILABILITY_LOW_MAX_SECONDS", "120"))
    )
    availability_night_max_seconds: float = field(
        default_factory=lambda: float(os.getenv("AVAILABILITY_NIGHT_MAX_SECONDS", "900"))
    )
    availability_night_start: int = field(
        default_factory=lambda: int(os.getenv("AVAILABILITY_NIGHT_START", "23"))
    )
    availability_night_end: int = field(
        default_factory=lambda: int(os.getenv("AVAILABILITY_NIGHT_END", "7"))
    )
    availability_conversation_idle: float = field(
        default_factory=lambda: float(os.getenv("AVAILABILITY_CONVERSATION_IDLE", "600"))
    )
    availability_refusal_cooldown: float = field(
        default_factory=lambda: float(os.getenv("AVAILABILITY_REFUSAL_COOLDOWN", "21600"))
    )
    availability_refusal_daily_max: int = field(
        default_factory=lambda: int(os.getenv("AVAILABILITY_REFUSAL_DAILY_MAX", "2"))
    )
    availability_refusal_valence: float = field(
        default_factory=lambda: float(os.getenv("AVAILABILITY_REFUSAL_VALENCE", "0.25"))
    )
    availability_refusal_tension: float = field(
        default_factory=lambda: float(os.getenv("AVAILABILITY_REFUSAL_TENSION", "55"))
    )

    self_review_enabled: bool = field(
        default_factory=lambda: os.getenv("SELF_REVIEW_ENABLED", "1") == "1"
    )
    self_review_time: str = field(
        default_factory=lambda: (os.getenv("SELF_REVIEW_TIME") or "23:40").strip()
    )
    self_review_max_rounds: int = field(
        default_factory=lambda: int(os.getenv("SELF_REVIEW_MAX_ROUNDS", "8"))
    )
    self_review_timeout: float = field(
        default_factory=lambda: float(os.getenv("SELF_REVIEW_TIMEOUT", "300"))
    )
    self_review_backoff: float = field(
        default_factory=lambda: float(os.getenv("SELF_REVIEW_BACKOFF", "3600"))
    )
    self_review_model: str = field(
        default_factory=lambda: (os.getenv("SELF_REVIEW_MODEL") or "").strip()
    )
    self_review_notify: bool = field(
        default_factory=lambda: os.getenv("SELF_REVIEW_NOTIFY", "0") == "1"
    )
    # 自己的本子：只允许她往 love/ 里写 Markdown 文档
    love_enabled: bool = field(default_factory=lambda: os.getenv("LOVE_ENABLED", "1") == "1")

    # 想法流：没人说话时她自己的心里话（不发送，只影响上下文）
    context_soft_limit: int = field(default_factory=lambda: int(os.getenv("CONTEXT_SOFT_LIMIT", "20000")))
    thoughts_enabled: bool = field(default_factory=lambda: os.getenv("THOUGHTS_ENABLED", "1") == "1")
    roadmap_enabled: bool = field(default_factory=lambda: os.getenv("ROADMAP_ENABLED", "1") == "1")
    roadmap_path: str = field(default_factory=lambda: os.getenv("ROADMAP_PATH", "docs/ROADMAP.md"))
    roadmap_max_chars: int = field(default_factory=lambda: int(os.getenv("ROADMAP_MAX_CHARS", "1500")))
    roadmap_owner_only: bool = field(default_factory=lambda: os.getenv("ROADMAP_OWNER_ONLY", "1") == "1")
    thoughts_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("THOUGHTS_INTERVAL_SECONDS", "1500"))
    )
    thoughts_max_daily: int = field(default_factory=lambda: int(os.getenv("THOUGHTS_MAX_DAILY", "40")))
    thoughts_window_start: int = field(default_factory=lambda: int(os.getenv("THOUGHTS_WINDOW_START", "8")))
    thoughts_window_end: int = field(default_factory=lambda: int(os.getenv("THOUGHTS_WINDOW_END", "24")))
    love_dir: str = field(default_factory=lambda: (os.getenv("LOVE_DIR") or "love").strip())
    love_max_chars: int = field(default_factory=lambda: int(os.getenv("LOVE_MAX_CHARS", "8000")))
    love_daily_max: int = field(default_factory=lambda: int(os.getenv("LOVE_DAILY_MAX", "5")))
    reflection_enabled: bool = field(default_factory=lambda: os.getenv("REFLECTION_ENABLED", "1") == "1")
    # 在场感：她此刻在哪、在做什么（每 15 分钟推进一次）
    presence_enabled: bool = field(default_factory=lambda: os.getenv("PRESENCE_ENABLED", "1") == "1")
    presence_stay_probability: float = field(
        default_factory=lambda: float(os.getenv("PRESENCE_STAY_PROBABILITY", "0.7"))
    )
    presence_min_minutes: int = field(default_factory=lambda: int(os.getenv("PRESENCE_MIN_MINUTES", "15")))
    presence_max_minutes: int = field(default_factory=lambda: int(os.getenv("PRESENCE_MAX_MINUTES", "90")))
    presence_history: int = field(default_factory=lambda: int(os.getenv("PRESENCE_HISTORY", "20")))
    presence_night_sleep: bool = field(
        default_factory=lambda: os.getenv("PRESENCE_NIGHT_SLEEP", "1") == "1"
    )

    mood_enabled: bool = field(default_factory=lambda: os.getenv("MOOD_ENABLED", "1") == "1")
    mood_style_map: bool = field(default_factory=lambda: os.getenv("MOOD_STYLE_MAP", "1") == "1")
    mood_fatigue_per_reply: float = field(
        default_factory=lambda: float(os.getenv("MOOD_FATIGUE_PER_REPLY", "0.012"))
    )
    mood_episode_enabled: bool = field(
        default_factory=lambda: os.getenv("MOOD_EPISODE_ENABLED", "1") == "1"
    )
    mood_episode_threshold: float = field(
        default_factory=lambda: float(os.getenv("MOOD_EPISODE_THRESHOLD", "0.34"))
    )
    mood_episode_min_hours: float = field(
        default_factory=lambda: float(os.getenv("MOOD_EPISODE_MIN_HOURS", "6"))
    )
    mood_episode_max_hours: float = field(
        default_factory=lambda: float(os.getenv("MOOD_EPISODE_MAX_HOURS", "48"))
    )

    # 性格层：长期倾向 + 年轮留痕
    relationship_enabled: bool = field(default_factory=lambda: os.getenv("RELATIONSHIP_ENABLED", "1") == "1")
    relationship_seed_owner: float = field(default_factory=lambda: float(os.getenv("RELATIONSHIP_SEED_OWNER", "35")))
    relationship_seed_default: float = field(default_factory=lambda: float(os.getenv("RELATIONSHIP_SEED_DEFAULT", "20")))
    relationship_influence: bool = field(
        default_factory=lambda: os.getenv("RELATIONSHIP_INFLUENCE", "1") == "1"
    )
    relationship_daily_cap: float = field(
        default_factory=lambda: float(os.getenv("RELATIONSHIP_DAILY_CAP", "8"))
    )
    relationship_decay_warmth: float = field(
        default_factory=lambda: float(os.getenv("RELATIONSHIP_DECAY_WARMTH", "1.0"))
    )
    relationship_decay_tension: float = field(
        default_factory=lambda: float(os.getenv("RELATIONSHIP_DECAY_TENSION", "3.0"))
    )
    relationship_neglect_days: float = field(
        default_factory=lambda: float(os.getenv("RELATIONSHIP_NEGLECT_DAYS", "7"))
    )
    personality_enabled: bool = field(
        default_factory=lambda: os.getenv("PERSONALITY_ENABLED", "1") == "1"
    )
    traits_now_gain: float = field(default_factory=lambda: float(os.getenv("TRAITS_NOW_GAIN", "1.0")))
    traits_base_gain: float = field(default_factory=lambda: float(os.getenv("TRAITS_BASE_GAIN", "0.6")))
    traits_mark_min_weight: float = field(
        default_factory=lambda: float(os.getenv("TRAITS_MARK_MIN_WEIGHT", "0.6"))
    )
    traits_max_dev: float = field(default_factory=lambda: float(os.getenv("TRAITS_MAX_DEV", "25")))
    traits_now_return: float = field(
        default_factory=lambda: float(os.getenv("TRAITS_NOW_RETURN", "0.06"))
    )
    traits_base_quiet_days: float = field(
        default_factory=lambda: float(os.getenv("TRAITS_BASE_QUIET_DAYS", "60"))
    )
    traits_base_return: float = field(
        default_factory=lambda: float(os.getenv("TRAITS_BASE_RETURN", "0.2"))
    )
    traits_narrative_days: float = field(
        default_factory=lambda: float(os.getenv("TRAITS_NARRATIVE_DAYS", "7"))
    )
    life_enabled: bool = field(default_factory=lambda: os.getenv("LIFE_ENABLED", "1") == "1")
    life_tick_seconds: int = field(default_factory=lambda: int(os.getenv("LIFE_TICK_SECONDS", "900")))
    life_event_probability: float = field(
        default_factory=lambda: float(os.getenv("LIFE_EVENT_PROBABILITY", "0.5"))
    )
    nightly_time: str = field(default_factory=lambda: os.getenv("NIGHTLY_TIME", "23:30"))
    nightly_grace_hours: int = field(default_factory=lambda: int(os.getenv("NIGHTLY_GRACE_HOURS", "6")))
    mood_baseline_valence: float = field(default_factory=lambda: float(os.getenv("MOOD_BASE_VALENCE", "0.44")))
    mood_baseline_arousal: float = field(default_factory=lambda: float(os.getenv("MOOD_BASE_AROUSAL", "0.38")))
    mood_baseline_energy: float = field(default_factory=lambda: float(os.getenv("MOOD_BASE_ENERGY", "0.70")))

    # 主动行为：戳一戳 / 空间说说
    proactive_enabled: bool = field(default_factory=lambda: os.getenv("PROACTIVE_ENABLED", "0") == "1")
    poke_enabled: bool = field(default_factory=lambda: os.getenv("POKE_ENABLED", "0") == "1")
    poke_target: int = field(default_factory=lambda: int(os.getenv("POKE_TARGET") or 0))
    poke_cooldown_seconds: int = field(
        default_factory=lambda: int(os.getenv("POKE_COOLDOWN_SECONDS", "10800"))
    )
    poke_daily_max: int = field(default_factory=lambda: int(os.getenv("POKE_DAILY_MAX", "3")))
    poke_idle_seconds: int = field(default_factory=lambda: int(os.getenv("POKE_IDLE_SECONDS", "5400")))
    poke_window_start: int = field(default_factory=lambda: int(os.getenv("POKE_WINDOW_START", "9")))
    poke_window_end: int = field(default_factory=lambda: int(os.getenv("POKE_WINDOW_END", "23")))
    poke_message_probability: float = field(
        default_factory=lambda: float(os.getenv("POKE_MESSAGE_PROBABILITY", "0.7"))
    )
    qzone_auto_feed_enabled: bool = field(
        default_factory=lambda: os.getenv("QZONE_AUTO_FEED_ENABLED", "0") == "1"
    )
    qzone_feed_daily_max: int = field(default_factory=lambda: int(os.getenv("QZONE_FEED_DAILY_MAX", "2")))
    qzone_feed_min_hours: int = field(default_factory=lambda: int(os.getenv("QZONE_FEED_MIN_HOURS", "3")))
    qzone_feed_impulse_probability: float = field(
        default_factory=lambda: float(os.getenv("QZONE_FEED_IMPULSE_PROBABILITY", "0.12"))
    )
    qzone_feed_chat_probability: float = field(
        default_factory=lambda: float(os.getenv("QZONE_FEED_CHAT_PROBABILITY", "0.15"))
    )
    qzone_feed_window_start: int = field(default_factory=lambda: int(os.getenv("QZONE_FEED_WINDOW_START", "10")))
    qzone_feed_window_end: int = field(default_factory=lambda: int(os.getenv("QZONE_FEED_WINDOW_END", "22")))
    qzone_feed_image_enabled: bool = field(
        default_factory=lambda: os.getenv("QZONE_FEED_IMAGE_ENABLED", "1") == "1"
    )
    qzone_feed_image_max: int = field(
        default_factory=lambda: int(os.getenv("QZONE_FEED_IMAGE_MAX", "1"))
    )

    # 自发私聊：她自己想起他、来找他说话（低频，默认每天最多 1 条）
    proactive_message_enabled: bool = field(
        default_factory=lambda: os.getenv("PROACTIVE_MESSAGE_ENABLED", "1") == "1"
    )
    proactive_message_target: int = field(
        default_factory=lambda: int(os.getenv("PROACTIVE_MESSAGE_TARGET") or 0)
    )
    proactive_message_daily_max: int = field(
        default_factory=lambda: int(os.getenv("PROACTIVE_MESSAGE_DAILY_MAX", "1"))
    )
    proactive_message_window_start: int = field(
        default_factory=lambda: int(os.getenv("PROACTIVE_MESSAGE_WINDOW_START", "7"))
    )
    proactive_message_window_end: int = field(
        default_factory=lambda: int(os.getenv("PROACTIVE_MESSAGE_WINDOW_END", "24"))
    )
    proactive_message_idle_seconds: int = field(
        default_factory=lambda: int(os.getenv("PROACTIVE_MESSAGE_IDLE_SECONDS", "5400"))
    )
    proactive_message_cooldown_seconds: int = field(
        default_factory=lambda: int(os.getenv("PROACTIVE_MESSAGE_COOLDOWN_SECONDS", "14400"))
    )
    proactive_message_threshold: float = field(
        default_factory=lambda: float(os.getenv("PROACTIVE_MESSAGE_THRESHOLD", "0.55"))
    )

    # 早安 / 晚安仪式（纯文字，各一天最多一次）

    # 文生图（给主动消息配一张随手拍）
    imagegen_enabled: bool = field(default_factory=lambda: os.getenv("IMAGEGEN_ENABLED", "1") == "1")
    imagegen_provider: str = field(default_factory=lambda: os.getenv("IMAGEGEN_PROVIDER", "zhipu"))
    imagegen_api_key: str = field(default_factory=lambda: os.getenv("IMAGEGEN_API_KEY", ""))
    imagegen_base: str = field(
        default_factory=lambda: os.getenv("IMAGEGEN_BASE", "https://open.bigmodel.cn/api/paas/v4")
    )
    imagegen_size: str = field(default_factory=lambda: os.getenv("IMAGEGEN_SIZE", "864x1152"))

    # 聊天回复里也可以顺手拍一张（她自己判断需不需要）
    image_reply_enabled: bool = field(
        default_factory=lambda: os.getenv("IMAGE_REPLY_ENABLED", "1") == "1"
    )
    image_reply_daily_max: int = field(
        default_factory=lambda: int(os.getenv("IMAGE_REPLY_DAILY_MAX", "6"))
    )
    image_reply_min_interval: float = field(
        default_factory=lambda: float(os.getenv("IMAGE_REPLY_MIN_INTERVAL", "90"))
    )
    # 画图（[[画: ...]]）：手绘小画，默认走免费档；单独配额
    image_draw_enabled: bool = field(
        default_factory=lambda: os.getenv("IMAGE_DRAW_ENABLED", "1") == "1"
    )
    image_draw_style: str = field(default_factory=lambda: os.getenv("IMAGE_DRAW_STYLE", "sketch"))
    image_draw_daily_max: int = field(
        default_factory=lambda: int(os.getenv("IMAGE_DRAW_DAILY_MAX", "5"))
    )
    image_draw_min_interval: float = field(
        default_factory=lambda: float(os.getenv("IMAGE_DRAW_MIN_INTERVAL", "180"))
    )
    imagegen_style: str = field(default_factory=lambda: os.getenv("IMAGEGEN_STYLE", "anime"))
    imagegen_model: str = field(default_factory=lambda: os.getenv("IMAGEGEN_MODEL", "flux"))
    imagegen_timeout: float = field(default_factory=lambda: float(os.getenv("IMAGEGEN_TIMEOUT", "120")))
    imagegen_retries: int = field(default_factory=lambda: int(os.getenv("IMAGEGEN_RETRIES", "3")))
    imagegen_max_per_day: int = field(default_factory=lambda: int(os.getenv("IMAGEGEN_MAX_PER_DAY", "1")))
    imagegen_dir: Path = field(default_factory=lambda: ROOT / "data" / "outbox")
    # 自拍（带人物一致性）单独走一条线：默认阿里云百炼 wan2.7-image（支持参考图）
    imagegen_selfie_provider: str = field(
        default_factory=lambda: os.getenv("IMAGEGEN_SELFIE_PROVIDER", "dashscope")
    )
    imagegen_wan_key: str = field(default_factory=lambda: os.getenv("DASHSCOPE_API_KEY", ""))
    imagegen_wan_model: str = field(
        default_factory=lambda: os.getenv("IMAGEGEN_WAN_MODEL", "wan2.7-image")
    )
    imagegen_wan_base: str = field(
        default_factory=lambda: os.getenv(
            "IMAGEGEN_WAN_BASE", "https://dashscope.aliyuncs.com/api/v1"
        )
    )
    imagegen_wan_size: str = field(default_factory=lambda: os.getenv("IMAGEGEN_WAN_SIZE", "2K"))
    profile_enabled: bool = field(default_factory=lambda: os.getenv("PROFILE_ENABLED", "1") == "1")
    profile_signature_hours: float = field(
        default_factory=lambda: float(os.getenv("PROFILE_SIGNATURE_HOURS", "20"))
    )
    profile_signature_max: int = field(
        default_factory=lambda: int(os.getenv("PROFILE_SIGNATURE_MAX", "24"))
    )
    imagegen_reference: Path = field(
        default_factory=lambda: ROOT / "assets" / "personas" / "xiaojingyu-ref-front.png"
    )

    # 安全 / 限速
    min_send_interval: float = field(default_factory=lambda: float(os.getenv("QB_MIN_SEND_INTERVAL", "1.0")))
    max_sends_per_minute: int = field(default_factory=lambda: int(os.getenv("QB_MAX_SENDS_PER_MINUTE", "90")))
    send_spacing: float = field(default_factory=lambda: float(os.getenv("QB_SEND_SPACING", "0.35")))
    send_soft_limit_per_minute: int = field(
        default_factory=lambda: int(os.getenv("QB_SEND_SOFT_LIMIT", "60"))
    )
    log_path: Path = field(default_factory=lambda: ROOT / "logs" / "qqbot.log")

    # ---- 主动性 v2（意图池 + λ 节流），默认关闭 ----
    proactive_v2_enabled: bool = field(
        default_factory=lambda: os.getenv("PROACTIVE_V2_ENABLED", "0") == "1"
    )
    proactive_v2_users: list[int] = field(
        default_factory=lambda: [
            int(item)
            for item in os.getenv("PROACTIVE_V2_USERS", "").split(",")
            if item.strip().isdigit()
        ]
    )
    initiative_daily_max: int = field(default_factory=lambda: int(os.getenv("INITIATIVE_DAILY_MAX", "2")))
    initiative_cooldown_seconds: int = field(
        default_factory=lambda: int(os.getenv("INITIATIVE_COOLDOWN_SECONDS", "14400"))
    )
    initiative_impulse_daily_max: int = field(
        default_factory=lambda: int(os.getenv("INITIATIVE_IMPULSE_DAILY_MAX", "2"))
    )
    initiative_repeat_threshold: float = field(
        default_factory=lambda: float(os.getenv("INITIATIVE_REPEAT_THRESHOLD", "0.8"))
    )
    initiative_warmth_gain: float = field(
        default_factory=lambda: float(os.getenv("INITIATIVE_WARMTH_GAIN", "0.4"))
    )
    initiative_backoff_days: int = field(
        default_factory=lambda: int(os.getenv("INITIATIVE_BACKOFF_DAYS", "3"))
    )
    initiative_memory_days: int = field(
        default_factory=lambda: int(os.getenv("INITIATIVE_MEMORY_DAYS", "14"))
    )
    initiative_share_image_enabled: bool = field(
        default_factory=lambda: os.getenv("INITIATIVE_SHARE_IMAGE", "0") == "1"
    )

    version: str = "0.1.0"


settings = Settings()
settings.db_path.parent.mkdir(parents=True, exist_ok=True)
settings.log_path.parent.mkdir(parents=True, exist_ok=True)
