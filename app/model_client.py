"""OpenAI-compatible JSON completion adapter for the travel agents."""

from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from app.telemetry import observe


class ModelError(RuntimeError):
    """A provider failure with a safe message for the CLI."""


class ModelClient:
    def __init__(
        self, http: httpx.Client, *, base_url: str, api_key: str, model: str,
        json_mode: bool = True,
    ):
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"https", "http"}
            or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or (parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"})
        ):
            raise ValueError("Use an HTTPS model base URL, or HTTP for a local test endpoint.")
        if not api_key or not model:
            raise ValueError("Configure the model name and API key.")
        self.http = http
        self.endpoint = base_url.rstrip("/") + "/chat/completions"
        self.key = api_key
        self.model = model
        self.json_mode = json_mode

    def complete[T: BaseModel](
        self, prompt: str, context: str, output: type[T], *, timeout: float,
        span_name: str = "model.coordinator.intake",
        response_schema: dict[str, Any] | None = None,
    ) -> T:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": context},
            ],
        }
        if response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": output.__name__,
                    "strict": True,
                    "schema": response_schema,
                },
            }
            payload["temperature"] = 0
        elif self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        with observe(span_name) as span:
            span.set_attribute("gen_ai.request.model", self.model)
            try:
                response = self.http.post(
                    self.endpoint, json=payload, timeout=timeout, follow_redirects=False,
                    headers={"Authorization": f"Bearer {self.key}"},
                )
                response.raise_for_status()
                body = response.json()
                usage = body.get("usage") or {}
                for provider_field, attribute in (
                    ("prompt_tokens", "gen_ai.usage.input_tokens"),
                    ("completion_tokens", "gen_ai.usage.output_tokens"),
                ):
                    value = usage.get(provider_field)
                    if type(value) is int and value >= 0:
                        span.set_attribute(attribute, value)
                choice = body["choices"][0]
                message = choice["message"]
                if choice.get("finish_reason") in {"length", "content_filter"} or message.get("refusal"):
                    raise ModelError("The model could not finish interpreting this request.")
                return output.model_validate_json(message["content"])
            except httpx.TimeoutException:
                raise ModelError("The model timed out. Try the request again.") from None
            except httpx.HTTPStatusError as error:
                raise ModelError(f"Model provider returned HTTP {error.response.status_code}.") from None
            except httpx.RequestError:
                raise ModelError("The model endpoint could not be reached.") from None
            except (ValueError, KeyError, TypeError, IndexError, AttributeError):
                if response_schema is not None:
                    raise ModelError("The model returned invalid flight tool parameters. Try again.") from None
                raise ModelError("The model returned an invalid intake response. Try rephrasing.") from None
