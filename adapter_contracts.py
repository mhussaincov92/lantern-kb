"""Shared adapter initialisation, validation, and registry lifecycle."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable, Iterable


_ADAPTER_ID = re.compile(r"^[a-z0-9_-]+$")


@dataclass(frozen=True)
class AdapterContract:
    """Pipeline-specific hooks layered over one consistent registry lifecycle."""

    pipeline: str
    base_class: type
    path_attributes: tuple[str, ...] = ()
    required_methods: tuple[str, ...] = ()
    validator: Callable[[Any], None] | None = None


def _adapter_key(adapter: Any, contract: AdapterContract) -> str:
    if not isinstance(adapter, contract.base_class):
        raise TypeError(
            f"Registered {contract.pipeline} adapters must inherit "
            f"{contract.base_class.__name__}."
        )

    raw_id = getattr(adapter, "adapter_id", None)
    if not isinstance(raw_id, str):
        raise ValueError(
            f"{contract.pipeline.capitalize()} adapter IDs must be strings "
            "using letters, digits, '_' or '-'."
        )
    adapter_id = raw_id.strip().casefold()
    if not adapter_id or not _ADAPTER_ID.fullmatch(adapter_id):
        raise ValueError(
            f"{contract.pipeline.capitalize()} adapter IDs must use letters, "
            "digits, '_' or '-'."
        )

    display_name = getattr(adapter, "display_name", None)
    if not isinstance(display_name, str) or not display_name.strip():
        raise ValueError(
            f"{contract.pipeline.capitalize()} adapters must declare a non-empty display_name."
        )

    for attribute in contract.path_attributes:
        path = getattr(adapter, attribute, None)
        if (
            not isinstance(path, str)
            or not path.startswith("/")
            or path.startswith("//")
            or any(character.isspace() for character in path)
            or "?" in path
            or "#" in path
            or any(part in {".", ".."} for part in path.split("/"))
        ):
            raise ValueError(
                f"{contract.pipeline.capitalize()} adapters must declare an "
                f"absolute {attribute}."
            )

    for method_name in contract.required_methods:
        base_method = getattr(contract.base_class, method_name, None)
        implementation = getattr(type(adapter), method_name, None)
        if not callable(implementation) or implementation is base_method:
            raise TypeError(
                f"{contract.pipeline.capitalize()} adapters must implement "
                f"{method_name}()."
            )

    if contract.validator is not None:
        contract.validator(adapter)

    return adapter_id


def register_adapter(
    registry: dict[str, Any],
    adapter: Any,
    contract: AdapterContract,
    *,
    replace: bool = False,
) -> str:
    """Validate and register one adapter using consistent duplicate semantics."""
    if not isinstance(replace, bool):
        raise TypeError("replace must be a boolean.")
    if not isinstance(registry, dict):
        raise TypeError("Adapter registry must be a dictionary.")

    adapter_id = _adapter_key(adapter, contract)
    if adapter_id in registry and not replace:
        raise ValueError(
            f"{contract.pipeline.capitalize()} adapter '{adapter_id}' "
            "is already registered."
        )
    registry[adapter_id] = adapter
    return adapter_id


def initialise_registry(
    adapter_classes: Iterable[type],
    contract: AdapterContract,
) -> dict[str, Any]:
    """Construct built-in adapters with the same validation used for extensions."""
    registry: dict[str, Any] = {}
    for adapter_class in adapter_classes:
        if (
            not isinstance(adapter_class, type)
            or not issubclass(adapter_class, contract.base_class)
        ):
            raise TypeError(
                f"Built-in {contract.pipeline} adapters must be classes derived "
                f"from {contract.base_class.__name__}."
            )
        try:
            adapter = adapter_class()
        except Exception as exc:
            raise RuntimeError(
                f"Could not initialise {contract.pipeline} adapter "
                f"'{adapter_class.__name__}'."
            ) from exc
        register_adapter(registry, adapter, contract)
    return registry


def available_adapters(registry: dict[str, Any]) -> tuple[str, ...]:
    """Return stable adapter IDs in deterministic order."""
    return tuple(sorted(registry))


def get_adapter(
    registry: dict[str, Any],
    adapter_id: str,
    pipeline: str,
) -> Any:
    """Resolve an adapter or report the registered choices."""
    key = str(adapter_id).strip().casefold()
    adapter = registry.get(key)
    if adapter is None:
        raise ValueError(
            f"Unknown {pipeline} adapter '{adapter_id}'. Available adapters: "
            + ", ".join(available_adapters(registry))
            + "."
        )
    return adapter


__all__ = [
    "AdapterContract",
    "available_adapters",
    "get_adapter",
    "initialise_registry",
    "register_adapter",
]
