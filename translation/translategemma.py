"""Local TranslateGemma backend for Russian to English translation.

The backend is intentionally optional.  The application can keep using Argos
when Transformers is not installed or while the TranslateGemma model is not
available locally.
"""

import gc
import importlib.util
import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Optional

from .translator import TranslationCache

logger = logging.getLogger("voice_translator.translation.translategemma")

TRANSLATEGEMMA_AVAILABLE = bool(
    importlib.util.find_spec("torch")
    and importlib.util.find_spec("transformers")
)


class TranslateGemmaTranslator:
    """Offline TranslateGemma 4B translator running on the CPU."""

    SOURCE_LANG = "ru"
    TARGET_LANG = "en"
    DEFAULT_MODEL_ID = "google/translategemma-4b-it"
    MAX_NEW_TOKENS = 40

    def __init__(
        self,
        cache_size: int = 100,
        model_id: str = DEFAULT_MODEL_ID,
        allow_download: bool = False,
    ):
        self._cache = TranslationCache(maxsize=cache_size)
        self.model_id = str(model_id or self.DEFAULT_MODEL_ID).strip()
        self.allow_download = bool(allow_download)
        self._processor = None
        self._model = None
        self._torch = None
        self._is_loaded = False
        self._lock = threading.Lock()
        self._executor = self._new_executor()

    @staticmethod
    def _new_executor() -> ThreadPoolExecutor:
        # One worker avoids competing with GigaAM on the four-core Intel CPU.
        return ThreadPoolExecutor(max_workers=1, thread_name_prefix="TranslateGemma")

    def load(self) -> bool:
        """Load the official model, downloading it on first use if necessary."""
        if not TRANSLATEGEMMA_AVAILABLE:
            logger.error(
                "TranslateGemma недоступен: установите transformers и torch"
            )
            return False

        with self._lock:
            if self._executor is None:
                self._executor = self._new_executor()
        if self._is_loaded:
            return True

        try:
            import torch
            from transformers import AutoProcessor, AutoModelForImageTextToText
            from transformers.utils import logging as transformers_logging

            # Не показываем служебные progress/warning-сообщения в Terminal:
            # подробный журнал приложения по-прежнему пишется в файл.
            transformers_logging.set_verbosity_error()
            transformers_logging.disable_progress_bar()

            logger.info("Загрузка TranslateGemma из %s на CPU...", self.model_id)
            pretrained_options = {}
            if not self.allow_download:
                # Первый запуск не должен зависать на загрузке многогигабайтной
                # модели. Если модель уже есть в HF-кэше, она загрузится локально;
                # иначе GUI мгновенно перейдёт на Argos.
                pretrained_options["local_files_only"] = True
                logger.info(
                    "TranslateGemma: ищем модель только локально; "
                    "автоскачивание отключено"
                )
            processor = AutoProcessor.from_pretrained(
                self.model_id,
                use_fast=False,
                **pretrained_options,
            )
            # Модель опубликована в bfloat16. Принудительный float32 почти
            # удваивает объём RAM и на Intel Mac приводит к SIGSEGV при
            # загрузке двух checkpoint shards.
            model = AutoModelForImageTextToText.from_pretrained(
                self.model_id,
                dtype=torch.bfloat16,
                **pretrained_options,
            )
            model.to("cpu")
            model.eval()

            with self._lock:
                self._torch = torch
                self._processor = processor
                self._model = model
                self._is_loaded = True
            logger.info("TranslateGemma загружен на CPU")
            return True
        except Exception as exc:
            logger.error("Ошибка загрузки TranslateGemma: %s", exc)
            self._processor = None
            self._model = None
            self._torch = None
            self._is_loaded = False
            return False

    def unload(self) -> None:
        """Release model memory and stop the translation worker."""
        with self._lock:
            self._is_loaded = False
            self._processor = None
            self._model = None
            self._torch = None
            executor = self._executor
            self._executor = None
        self._cache.clear()
        if executor:
            executor.shutdown(wait=False, cancel_futures=True)
        gc.collect()
        logger.info("TranslateGemma выгружен")

    def _translate_loaded(self, text: str) -> str:
        """Translate one phrase using TranslateGemma's official chat template."""
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "source_lang_code": self.SOURCE_LANG,
                        "target_lang_code": self.TARGET_LANG,
                        "text": text,
                    }
                ],
            }
        ]

        processor = self._processor
        model = self._model
        torch = self._torch
        inputs = processor.apply_chat_template(
            messages,
            tokenize=True,
            add_generation_prompt=True,
            return_dict=True,
            return_tensors="pt",
        )
        if hasattr(inputs, "to"):
            inputs = inputs.to("cpu")
        else:
            inputs = {
                key: value.to("cpu") if hasattr(value, "to") else value
                for key, value in inputs.items()
            }

        # Для текстового перевода изображений нет: token_type_ids полностью
        # нулевые. Их удаление выбирает обычную causal mask и сохраняет
        # совместимость с torch 2.2 на Intel macOS (ветка image-mask требует
        # torch >= 2.6).
        token_type_ids = inputs.get("token_type_ids")
        if token_type_ids is not None and not torch.any(token_type_ids != 0):
            inputs.pop("token_type_ids", None)

        input_len = inputs["input_ids"].shape[-1]
        eos_token_ids = []
        generation_config = getattr(model, "generation_config", None)
        configured_eos = getattr(generation_config, "eos_token_id", None)
        if isinstance(configured_eos, int):
            eos_token_ids.append(configured_eos)
        elif configured_eos:
            eos_token_ids.extend(configured_eos)
        tokenizer = getattr(processor, "tokenizer", None)
        if tokenizer is not None:
            end_of_turn_id = tokenizer.convert_tokens_to_ids("<end_of_turn>")
            if isinstance(end_of_turn_id, int) and end_of_turn_id >= 0:
                eos_token_ids.append(end_of_turn_id)
        eos_token_ids = list(dict.fromkeys(eos_token_ids))
        with torch.inference_mode():
            output = model.generate(
                **inputs,
                do_sample=False,
                # Перевод обычно укладывается в несколько десятков токенов;
                # ограничение не даёт CPU продолжать бессмысленную генерацию
                # при неожиданном отсутствии EOS.
                max_new_tokens=self.MAX_NEW_TOKENS,
                eos_token_id=eos_token_ids or None,
            )
        generated = output[0][input_len:]
        decoded = processor.decode(generated, skip_special_tokens=True).strip()
        # В некоторых версиях токенизатора <end_of_turn> не помечен как
        # special token, поэтому skip_special_tokens его не удаляет.
        return decoded.split("<end_of_turn>", 1)[0].strip()

    def translate(self, text: str) -> Optional[str]:
        """Translate text synchronously, using the shared LRU cache."""
        if not text or not text.strip():
            return None
        text = text.strip()

        cached = self._cache.get(text)
        if cached is not None:
            return cached
        if not self._is_loaded or self._model is None:
            logger.error("TranslateGemma не загружен")
            return None

        try:
            start_time = time.time()
            with self._lock:
                translated = self._translate_loaded(text)
            self._cache.put(text, translated)
            logger.debug(
                "TranslateGemma перевёл за %.3fs: %s → %s",
                time.time() - start_time,
                text[:30],
                translated[:30],
            )
            return translated
        except Exception as exc:
            logger.error("Ошибка перевода TranslateGemma: %s", exc)
            return None

    def translate_async(self, text: str) -> Future:
        """Translate text without blocking the GUI thread."""
        with self._lock:
            if self._executor is None:
                self._executor = self._new_executor()
            return self._executor.submit(self.translate, text)

    @property
    def is_loaded(self) -> bool:
        return self._is_loaded

    @property
    def cache_stats(self) -> dict:
        return self._cache.stats

    def __enter__(self):
        self.load()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.unload()
