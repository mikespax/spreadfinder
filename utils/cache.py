import json
from datetime import datetime, timedelta
import threading
import logging

class LocalCache:
    def __init__(self, cache_file='local_cache.json'):
        self.cache_file = cache_file
        self.cache = self.load_cache()
        self.lock = threading.Lock()

    def load_cache(self):
        try:
            with open(self.cache_file, 'r') as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    @staticmethod
    def clear_cache():
        local_cache.clear()
        logging.info("Cache cleared")

    def save_cache(self):
        with open(self.cache_file, 'w') as f:
            json.dump(self.cache, f)

    def get(self, key):
        with self.lock:
            if key in self.cache:
                cache_value, timestamp, expiration = self.cache[key]
                now = datetime.now()
                if expiration:
                    if now < datetime.fromisoformat(expiration):
                        return cache_value[0] if len(cache_value) == 1 else cache_value
                elif now - datetime.fromisoformat(timestamp) < timedelta(hours=72):
                    return cache_value[0] if len(cache_value) == 1 else cache_value
                # Remove expired item
                del self.cache[key]
                self.save_cache()
        return None

    def set(self, key, value, expiration=None):
        with self.lock:
            timestamp = datetime.now().isoformat()
            if expiration:
                expiration = (datetime.now() + expiration).isoformat()
            # If value is a tuple, store it directly; otherwise, wrap it in a tuple
            cache_value = value if isinstance(value, tuple) else (value,)
            self.cache[key] = (cache_value, timestamp, expiration)
            self.save_cache()


    def clear_old_entries(self):
        with self.lock:
            now = datetime.now()
            expired_keys = [
                k for k, v in self.cache.items()
                if (v[2] and now > datetime.fromisoformat(v[2])) or
                   (not v[2] and now - datetime.fromisoformat(v[1]) >= timedelta(hours=72))
            ]
            for key in expired_keys:
                del self.cache[key]
            self.save_cache()

    def clear(self):
        with self.lock:
            self.cache = {}
            self.save_cache()

    def delete(self, key):
        with self.lock:
            if key in self.cache:
                del self.cache[key]
                self.save_cache()

local_cache = LocalCache()
