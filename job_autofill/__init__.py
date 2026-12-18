"""job_autofill – fill job application forms from a candidate profile, with an LLM for new questions."""
from .agent import ApplicationAgent, ApplicationResult, FieldAction, apply_to_job, fill_current_page, resolve_answers
from .ask import Question, Reply, terminal_ask
from .fields import Field, PageSnapshot, snapshot
from .llm import AnswerEngine, ClaudeAnswerEngine, JobContext, NoLLMEngine, OllamaEngine, OpenAICompatibleEngine
from .sites import PRESETS, Preset, SiteMemory, detect_preset
from .profile import Profile
from .routing import Redactor, RemoteEngine, RouterEngine, Route, build_router
from .cvfacts import CVFacts, parse_cv
from .api import AutoFill, engine_from_settings, load_env
from .config import ConfigError, Issue
from .guard import GuardLimits, LoopGuard, Stopped
from .notify import (CallbackNotifier, MultiNotifier, Notifier, NotifySettings, NtfyNotifier, TelegramNotifier,
                     notifier_from_settings)
from .rules import Answer, rule_answer
from .translate import Translator
from .i18n import detect_language
from .ops import DailyLog, cleanup, keep_awake

__all__ = ["Question", "Reply", "terminal_ask",
    "ApplicationAgent", "ApplicationResult", "FieldAction", "apply_to_job", "fill_current_page",
    "resolve_answers", "Field", "PageSnapshot", "snapshot", "AnswerEngine", "ClaudeAnswerEngine",
    "JobContext", "NoLLMEngine", "OllamaEngine", "PRESETS", "Preset", "SiteMemory", "detect_preset", "OpenAICompatibleEngine", "Profile", "Answer", "rule_answer",
    "Redactor", "RemoteEngine", "RouterEngine", "Route", "build_router", "CVFacts", "parse_cv",
    "AutoFill", "engine_from_settings", "load_env", "ConfigError", "Issue", "GuardLimits", "LoopGuard", "Stopped",
    "Notifier", "NotifySettings", "TelegramNotifier", "NtfyNotifier", "CallbackNotifier", "MultiNotifier",
    "notifier_from_settings", "Translator", "detect_language", "DailyLog", "cleanup", "keep_awake",
]
__version__ = "0.9.1"
