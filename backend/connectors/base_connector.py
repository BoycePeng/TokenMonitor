from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class BaseConnector(ABC):
    @abstractmethod
    async def login_check(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def discover(self) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def capture(self) -> Any:
        raise NotImplementedError

    @abstractmethod
    def parse(self, raw_data: Any) -> Any:
        raise NotImplementedError
