"""GatedVlm 안에서만 승인한 사본을 구독 CLI 비전 모델에 보낸다."""
from pathlib import Path

from pydantic import ValidationError

from refundkeeper.assistant.subscription_cli import CliFailure, Route, SubscriptionCli
from refundkeeper.extract.vlm import RawExtraction


class ApprovedCliVlm:
    def __init__(self, cli: SubscriptionCli, route: Route, images: dict[Path, bytes]):
        self.cli = cli
        self.route = route
        self.images = images
        self.name = f"{route.provider} · {route.model}"

    def extract(self, masked_images: list[Path], masked_text: str, doc_kinds: dict[str, str]) -> RawExtraction:
        payload = tuple((path.name, self.images[path]) for path in masked_images)
        if not payload or len(payload) > 20 or sum(len(content) for _, content in payload) > 12_000_000:
            raise CliFailure("image_limit")
        try:
            result = RawExtraction.model_validate(self.cli.call(self.route, masked_text, images=payload))
        except ValidationError:
            raise CliFailure("invalid_response") from None
        if "items" not in result.model_fields_set or len(result.items) > 200:
            raise CliFailure("invalid_response")
        return result
