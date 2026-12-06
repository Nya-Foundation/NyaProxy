"""
Loads NyaProxy configuration through Nacho and exposes it as typed settings.

Nacho owns storage, the browser editor, and change events. Everything else in
NyaProxy reads ``ConfigManager.settings`` and never touches Nacho directly.
"""

import logging
import os
from typing import Callable, List, Optional

from nacho import FileStorageBackend, Nacho, NachoOrchestrator, RemoteStorageBackend
from nacho import ValidationError as SchemaValidationError
from pydantic import ValidationError

from nya.common.exceptions import ConfigurationError

from .settings import ApiSettings, Settings, format_validation_error, json_schema

logger = logging.getLogger(__name__)


def _check_settings(data: dict) -> None:
    try:
        Settings.model_validate(data)
    except ValidationError as e:
        raise SchemaValidationError(format_validation_error(e)) from e


class ConfigManager:
    def __init__(
        self,
        config_path: Optional[str] = None,
        remote_url: Optional[str] = None,
        remote_api_key: Optional[str] = None,
        remote_app_name: Optional[str] = None,
    ):
        """
        Args:
            config_path: Local configuration file; ignored when ``remote_url`` is set
            remote_url: Nacho server to load configuration from
            remote_api_key: Credential for the Nacho server
            remote_app_name: Application name on the Nacho server

        Raises:
            ConfigurationError: The configuration is missing or invalid
        """
        self.config_path = config_path
        self.remote_url = remote_url

        if not remote_url and not (config_path and os.path.exists(config_path)):
            raise ConfigurationError(f"Configuration file not found: {config_path}")

        storage: FileStorageBackend | RemoteStorageBackend
        if remote_url:
            logger.info(f"Using remote configuration server: {remote_url}")
            storage = RemoteStorageBackend(
                url=remote_url,
                api_key=remote_api_key,
                app_name=remote_app_name,
                watch=True,
            )
        else:
            logger.info(f"Using local configuration file: {config_path}")
            storage = FileStorageBackend(config_path)

        # The validator makes Nacho refuse anything the settings models would,
        # so a save from the config UI fails there instead of being written
        # to disk and rejected here afterwards.
        try:
            self.client = Nacho(
                storage=storage,
                schema=json_schema(),
                validator=_check_settings,
                env_prefix="NYA",
                events=True,
            )
        except SchemaValidationError as e:
            raise ConfigurationError(e.errors) from e

        self.settings = Settings.model_validate(self.client.get_all())

        self._listeners: List[Callable[[Settings, Settings], None]] = []
        self.client.on_change("@global", priority=10)(self._on_change)

        self.orchestrator = self._init_orchestrator()

    def api(self, api_name: str) -> ApiSettings:
        return self.settings.apis[api_name]

    def subscribe(self, listener: Callable[[Settings, Settings], None]) -> None:
        """
        Call ``listener(old, new)`` after each reload.

        Listeners run on the thread that changed the configuration, which is
        not necessarily the event loop's.
        """
        self._listeners.append(listener)

    def reload(self) -> None:
        """Re-read the configuration source, e.g. after the file was edited."""
        try:
            self.client.load()
        except Exception as e:
            logger.error(f"Configuration reload failed; keeping current settings: {e}")

    def _on_change(self, **_) -> None:
        """Swap in settings built from the changed configuration."""
        old, self.settings = (
            self.settings,
            Settings.model_validate(self.client.get_all()),
        )
        new = self.settings
        guard = getattr(self.orchestrator, "auth", None)
        if guard is not None:
            guard.api_key = new.server.master_key
        for listener in self._listeners:
            listener(old, new)

    def _init_orchestrator(self) -> Optional[NachoOrchestrator]:
        """The browser config editor, available only for a local file."""
        if self.remote_url:
            return None
        # The editor is an admin surface, so it gets the master key only.
        return NachoOrchestrator(
            apps={"NyaProxy": self.client},
            logger=logger,
            api_key=self.settings.server.master_key,
        )
