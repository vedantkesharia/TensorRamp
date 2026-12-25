import os
from dataclasses import dataclass

@dataclass(frozen=True)
class Settings:
    database_url: str

    @classmethod
    def from_env(cls):
        url = os.getenv('TENSORRAMP_DATABASE_URL', '')
        if not url.startswith('postgresql+psycopg://'):
            raise ValueError('TENSORRAMP_DATABASE_URL must use postgresql+psycopg')
        return cls(url)
