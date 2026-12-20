"""Caché con TTL para reducir consultas a Notion y al espejo.

- L1: en memoria del proceso, thread-safe, con eviction LRU al alcanzar max_size.
- L2 (opcional): Redis, si hay `REDIS_URL`. Se comparte entre los 4 workers y sobrevive a un redeploy,
  así una consulta que ya hizo un worker no la repite otro. Sin `REDIS_URL` (o si Redis se cae) todo
  sigue como antes, solo en memoria: Redis nunca puede romper una respuesta.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Dict, Optional, Tuple

log = logging.getLogger("tomi.cache")

# TTL más largo y caché más grande: descargan Notion en vez de competir con él.
DEFAULT_TTL = int(os.getenv("TOMI_CACHE_TTL", "600"))
DEFAULT_MAX_SIZE = int(os.getenv("TOMI_CACHE_MAX_SIZE", "2000"))


class _RedisL2:
    """Caché compartida en Redis. Todo es a prueba de fallas: ante cualquier error se apaga 30 s."""

    def __init__(self, url: str, prefijo: str = "tomi:cache:"):
        self.url = url
        self.prefijo = prefijo
        self._r = None
        self._apagado_hasta = 0.0
        self.hits = 0
        self.misses = 0
        self.errores = 0

    def _cliente(self):
        if time.time() < self._apagado_hasta:
            return None
        if self._r is None:
            try:
                import redis
                self._r = redis.Redis.from_url(self.url, socket_timeout=0.5, socket_connect_timeout=0.5,
                                               decode_responses=True)
            except Exception as e:  # noqa: BLE001
                self._fallo(e)
                return None
        return self._r

    def _fallo(self, e: Exception) -> None:
        self.errores += 1
        self._apagado_hasta = time.time() + 30
        self._r = None
        log.warning("Redis no responde (%s); la caché sigue solo en memoria 30 s", type(e).__name__)

    def get(self, key: str) -> Optional[Any]:
        r = self._cliente()
        if r is None:
            return None
        try:
            raw = r.get(self.prefijo + key)
        except Exception as e:  # noqa: BLE001
            self._fallo(e)
            return None
        if raw is None:
            self.misses += 1
            return None
        self.hits += 1
        try:
            return json.loads(raw)
        except ValueError:
            return None

    def set(self, key: str, value: Any, ttl: int) -> None:
        r = self._cliente()
        if r is None:
            return
        try:
            raw = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return  # algo que no es JSON (no debería pasar): queda solo en memoria
        try:
            r.set(self.prefijo + key, raw, ex=max(int(ttl), 1))
        except Exception as e:  # noqa: BLE001
            self._fallo(e)

    def clear(self) -> None:
        r = self._cliente()
        if r is None:
            return
        try:
            claves = list(r.scan_iter(match=self.prefijo + "*", count=500))
            for i in range(0, len(claves), 500):
                r.delete(*claves[i:i + 500])
        except Exception as e:  # noqa: BLE001
            self._fallo(e)


def _crear_l2() -> Optional[_RedisL2]:
    url = os.getenv("REDIS_URL", "").strip()
    return _RedisL2(url, os.getenv("REDIS_PREFIX", "tomi:cache:")) if url else None


class TTLCache:
    """Caché con TTL por entrada, eviction LRU y, si hay Redis, un segundo nivel compartido."""

    def __init__(self, ttl_seconds: int = DEFAULT_TTL, max_size: int = DEFAULT_MAX_SIZE,
                 l2: Optional[_RedisL2] = None):
        self._store: "OrderedDict[str, Tuple[Any, float]]" = OrderedDict()
        self._lock = threading.Lock()
        self.ttl = ttl_seconds
        self.max_size = max_size
        self._hits = 0
        self._misses = 0
        self.l2 = l2
        # Lo que viene de Redis se guarda en memoria solo un rato: así un clear o un cambio llega a todos.
        self.l1_ttl_redis = int(os.getenv("REDIS_L1_TTL", "10"))

    def _poner(self, key: str, value: Any, ttl: float) -> None:
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            elif len(self._store) >= self.max_size:
                # LRU: descartar el menos usado recientemente (primero de la cola)
                self._store.popitem(last=False)
            self._store[key] = (value, time.time() + ttl)

    def get(self, key: str) -> Optional[Any]:
        with self._lock:
            entry = self._store.get(key)
            if entry:
                value, expiry = entry
                if time.time() <= expiry:
                    self._store.move_to_end(key)  # marcar como usado recientemente (LRU)
                    self._hits += 1
                    return value
                self._store.pop(key, None)
        if self.l2 is not None:
            value = self.l2.get(key)
            if value is not None:
                self._poner(key, value, min(self.ttl, self.l1_ttl_redis))
                with self._lock:
                    self._hits += 1
                return value
        with self._lock:
            self._misses += 1
        return None

    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        ttl = self.ttl if ttl is None else ttl
        self._poner(key, value, ttl)
        if self.l2 is not None:
            self.l2.set(key, value, ttl)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self._hits = 0
            self._misses = 0
        if self.l2 is not None:
            self.l2.clear()

    def stats(self) -> Dict[str, Any]:
        total = self._hits + self._misses
        return {
            "size": len(self._store),
            "max_size": self.max_size,
            "ttl_seconds": self.ttl,
            "hits": self._hits,
            "misses": self._misses,
            "hit_rate": round(self._hits / total, 3) if total else 0.0,
            "redis": ({"hits": self.l2.hits, "misses": self.l2.misses, "errores": self.l2.errores}
                      if self.l2 is not None else None),
        }


# Caché global para queries Notion
notion_cache = TTLCache(l2=_crear_l2())


def hash_key(*parts: Any) -> str:
    """Genera una clave determinística para tuplas (db_id, filter), (page_id, props), etc."""
    payload = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def cached(prefix: str, key_fn: Callable[..., str]):
    """Decorator que cachea el resultado de una función usando key_fn(*args, **kwargs)."""
    def wrap(fn: Callable):
        def inner(*args, **kwargs):
            key = f"{prefix}:{key_fn(*args, **kwargs)}"
            hit = notion_cache.get(key)
            if hit is not None:
                return hit
            result = fn(*args, **kwargs)
            if result is not None:
                notion_cache.set(key, result)
            return result
        return inner
    return wrap
