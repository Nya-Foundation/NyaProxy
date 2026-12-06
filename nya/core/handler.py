"""
Request preparation: routing, policy checks, and upstream header/body rewriting.
"""

import logging
import random
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import orjson

from ..common.constants import API_PATH_PREFIX
from ..common.exceptions import MissingAPIKeyError, VariablesConfigurationError
from ..common.models import ProxyRequest
from ..utils.header import HeaderUtils
from ..utils.substitution import apply_body_substitutions

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ..config.manager import ConfigManager
    from ..config.settings import ApiSettings, Settings


class RequestHandler:
    def __init__(self, config: "ConfigManager"):
        self.config = config

    def prepare_request(self, request: ProxyRequest) -> None:
        """
        Route the request and pin the API settings it will be processed under.

        Leaves ``request.api_name`` empty when no configured API matches.
        """
        settings = self.config.settings
        api_name, trail_path = self.parse_request(request, settings)
        if not api_name:
            return
        request.api_name = api_name

        api = settings.apis[api_name]
        request.settings = api
        request.trail_path = trail_path

        target_url = f"{api.endpoint.rstrip('/')}{trail_path}"
        if request._url.query:
            target_url = f"{target_url}?{request._url.query}"
        request.url = target_url

        request._rate_limited = self.should_enforce_rate_limit(api, trail_path)

        trusted_proxies = settings.server.trusted_proxies
        if HeaderUtils.is_trusted_proxy(request.ip, trusted_proxies):
            proxy_ip = HeaderUtils.parse_source_ip_address(request.headers)
            if proxy_ip:
                logger.debug(
                    f"Resolved client IP {proxy_ip} from headers "
                    f"(trusted peer {request.ip})"
                )
                request.ip = proxy_ip
        elif trusted_proxies:
            logger.debug(
                f"Peer {request.ip} is not in trusted_proxies; "
                "forwarding headers ignored and quotas apply to the peer"
            )

        request.user = self.get_proxy_api_key(request)
        if request.user and request.user == settings.server.master_key:
            request.priority = 2

    @staticmethod
    def parse_request(request: ProxyRequest, settings: "Settings") -> tuple[str, str]:
        """
        Resolve ``/api/<segment>/<rest>`` to ``(api_name, "/<rest>")``.

        The API name is empty when the segment matches no configured API.
        """
        path = request._url.path
        if not path or not path.startswith(API_PATH_PREFIX):
            return "", "/"

        segment, _, rest = path[len(API_PATH_PREFIX) :].partition("/")
        api_name = settings.routes.get(segment)
        if not api_name:
            if segment:
                logger.warning(f"No API configuration found for endpoint: {segment}")
            return "", "/"
        return api_name, f"/{rest}"

    def validate_request_policy(self, request: ProxyRequest) -> tuple[int, str] | None:
        """
        Check a prepared request against its API's method and path policy.

        Returns None when allowed, otherwise ``(status_code, message)``.
        """
        api = request.settings

        if request.method.upper() not in api.allowed_methods:
            return (
                405,
                f"NyaProxy: Method {request.method.upper()} is not allowed for this API",
            )

        if not api.allowed_paths.enabled:
            return None

        allowed_on_match = api.allowed_paths.mode == "whitelist"
        if self._matches_path(request.trail_path, api.allowed_paths.paths) == (
            allowed_on_match
        ):
            return None

        return 403, "NyaProxy: The request path is prohibited for this API"

    @staticmethod
    def _matches_path(path: str, patterns: list[str]) -> bool:
        """Match exact paths and explicit trailing-``*`` prefixes."""
        for pattern in patterns or []:
            if pattern == "*" or pattern == path:
                return True
            if pattern.endswith("*") and path.startswith(pattern[:-1]):
                return True
        return False

    @staticmethod
    def get_proxy_api_key(request: ProxyRequest) -> str | None:
        """The credential the client presented to NyaProxy, if any."""
        authorization = request.headers.get("Authorization")
        return authorization.split("Bearer ")[-1] if authorization else None

    def should_enforce_rate_limit(self, api: "ApiSettings", path: str) -> bool:
        if not api.rate_limit.enabled:
            return False
        return self._matches_path(path, api.rate_limit.rate_limit_paths or ["*"])

    def process_request_body(self, request: ProxyRequest) -> None:
        """Apply the API's body substitution rules to a JSON request."""
        content_type = request.headers.get("content-type", "").lower()
        if "application/json" not in content_type:
            return

        rules = request.settings.body_rules
        if not rules:
            return

        # A body that is not a JSON object or array goes upstream untouched.
        body = apply_body_substitutions(request.content, rules)
        if isinstance(body, (dict, list)):
            request.content = orjson.dumps(body)

    async def process_request_headers(self, request: ProxyRequest) -> None:
        """
        Build the upstream headers: the selected key plus the API's templates.

        Raises:
            MissingAPIKeyError: No upstream key was selected for the request
            VariablesConfigurationError: A header template cannot be rendered
        """
        api = request.settings

        if not request.api_key:
            raise MissingAPIKeyError(request.api_name)

        var_values = {api.key_variable: request.api_key}
        request.headers["host"] = str(urlparse(request.url).netloc)

        try:
            for var in HeaderUtils.extract_required_variables(api.headers):
                if var != api.key_variable:
                    var_values[var] = random.choice(api.values(var))

            # process_headers drops the client's Authorization, which
            # authenticates the caller to NyaProxy and must not go upstream.
            request.headers = HeaderUtils.process_headers(
                api.headers, var_values, original_headers=dict(request.headers)
            )
        except Exception as e:
            raise VariablesConfigurationError(
                f"Header processing failed for {request.api_name}: {e}"
            ) from e
