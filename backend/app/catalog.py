"""Model catalog: public alias -> ordered list of deployments."""

import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import yaml

from app.pricing import to_decimal


@dataclass
class Deployment:
    name: str
    alias: str
    provider: str
    upstream_model: str
    input_price_per_1m: Decimal
    output_price_per_1m: Decimal

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "alias": self.alias,
            "provider": self.provider,
            "upstream_model": self.upstream_model,
            "input_price_per_1m": format(self.input_price_per_1m, "f"),
            "output_price_per_1m": format(self.output_price_per_1m, "f"),
        }


@dataclass
class Catalog:
    aliases: dict[str, list[Deployment]] = field(default_factory=dict)
    # faults declared in the config file, applied on startup
    initial_faults: dict[str, dict] = field(default_factory=dict)

    def get(self, alias: str) -> list[Deployment] | None:
        return self.aliases.get(alias)

    def all_deployments(self) -> list[Deployment]:
        return [d for deps in self.aliases.values() for d in deps]

    def find_deployment(self, name: str) -> Deployment | None:
        return next((d for d in self.all_deployments() if d.name == name), None)


class CatalogError(ValueError):
    pass


def parse_catalog(data: dict, known_providers: set[str] | None = None) -> Catalog:
    if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
        raise CatalogError("catalog must have a 'models' mapping")

    catalog = Catalog()
    seen_names: set[str] = set()

    for alias, spec in data["models"].items():
        deployments_spec = spec.get("deployments") if isinstance(spec, dict) else None
        if not deployments_spec:
            raise CatalogError(f"alias '{alias}' has no deployments")

        deployments = []
        for i, dep in enumerate(deployments_spec):
            try:
                name = dep.get("name") or f"{alias}-{i + 1}"
                deployment = Deployment(
                    name=name,
                    alias=alias,
                    provider=dep["provider"],
                    upstream_model=dep["model"],
                    input_price_per_1m=to_decimal(dep["input_price_per_1m"]),
                    output_price_per_1m=to_decimal(dep["output_price_per_1m"]),
                )
            except KeyError as e:
                raise CatalogError(f"deployment #{i + 1} of '{alias}' is missing {e}") from e

            if name in seen_names:
                raise CatalogError(f"deployment name '{name}' is used twice")
            if known_providers is not None and deployment.provider not in known_providers:
                raise CatalogError(f"unknown provider '{deployment.provider}' in '{name}'")
            seen_names.add(name)
            deployments.append(deployment)

            if dep.get("fault"):
                catalog.initial_faults[name] = dep["fault"]

        catalog.aliases[alias] = deployments

    return catalog


def load_catalog(path: str | Path, known_providers: set[str] | None = None) -> Catalog:
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    data = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
    return parse_catalog(data, known_providers)
