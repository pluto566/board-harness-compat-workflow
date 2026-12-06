"""Content-addressed BoardArtifactV2 cache store and canonical dict deserialization."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    ElectricalAttr,
)
from ..io_utils import (
    ConfirmationRequiredV2,
    atomic_write_bytes,
    atomic_write_json,
    require,
    sha256_bytes,
    strict_json_object,
)


def board_artifact_from_dict(data: dict[str, Any], source: str = "cas") -> BoardArtifactV2:
    """Reconstruct an immutable BoardArtifactV2 from canonical dict representation."""
    connectors: list[BoardConnectorV2] = []
    for c_raw in data.get("connectors", ()):
        pins: list[BoardPinV2] = []
        for p_raw in c_raw.get("pins", ()):
            e_raw = p_raw["electrical"]
            elec = ElectricalAttr(
                bus_group=e_raw["bus_group"],
                protocol=e_raw["protocol"],
                role=e_raw["role"],
                voltage_nom_mv=e_raw.get("voltage_nom_mv"),
                voltage_min_mv=e_raw.get("voltage_min_mv"),
                voltage_max_mv=e_raw.get("voltage_max_mv"),
                max_tolerant_mv=e_raw.get("max_tolerant_mv"),
                current_ma=e_raw.get("current_ma"),
                isolation_domain=e_raw.get("isolation_domain", "ISO0"),
                diff_pair_id=e_raw.get("diff_pair_id"),
                active_low=e_raw.get("active_low"),
                pull_type=e_raw.get("pull_type"),
                pinmux_group=e_raw.get("pinmux_group"),
                signal_name=e_raw.get("signal_name", ""),
                direction=e_raw.get("direction", ""),
            )
            pins.append(
                BoardPinV2(
                    board_id=p_raw["board_id"],
                    connector_ref=p_raw["connector_ref"],
                    cavity_id=p_raw["cavity_id"],
                    pad_id=p_raw["pad_id"],
                    net_name=p_raw["net_name"],
                    electrical=elec,
                    device_pins=tuple(p_raw.get("device_pins", ())),
                    pin_names=tuple(p_raw.get("pin_names", ())),
                    series_components=tuple(p_raw.get("series_components", ())),
                    x_um=p_raw.get("x_um"),
                    y_um=p_raw.get("y_um"),
                    sources=tuple((str(k), str(v)) for k, v in p_raw.get("sources", ())),
                )
            )
        connectors.append(
            BoardConnectorV2(
                board_id=c_raw["board_id"],
                connector_ref=c_raw["connector_ref"],
                part_number=c_raw["part_number"],
                footprint_name=c_raw.get("footprint_name", ""),
                pins=tuple(pins),
                layer=c_raw.get("layer", "top"),
                rotation_deg=c_raw.get("rotation_deg", 0),
                x_um=c_raw.get("x_um", 0),
                y_um=c_raw.get("y_um", 0),
                geometry_verified=bool(c_raw.get("geometry_verified", False)),
                evidence_tier=c_raw.get("evidence_tier", "eda_verified"),
                source=c_raw.get("source", ""),
            )
        )

    nets = tuple((str(net), tuple(str(m) for m in members)) for net, members in data.get("nets", ()))
    digests = tuple((str(k), str(v)) for k, v in data.get("digests", ()))
    identity = tuple((str(k), str(v)) for k, v in data.get("project_identity", ()))
    return BoardArtifactV2(
        artifact_id=data["artifact_id"],
        board_id=data["board_id"],
        family=data["family"],
        revision=data["revision"],
        role=data["role"],
        source_adapter=data["source_adapter"],
        evidence_tier=data["evidence_tier"],
        connectors=tuple(connectors),
        nets=nets,
        digests=digests,
        editor_version=data.get("editor_version"),
        project_identity=identity,
    )


class ArtifactCacheStore:
    """Content-addressed incremental cache for BoardArtifactV2 sealed by local trust anchors."""

    def __init__(self, cache_dir: Path, trust_root: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.trust_root = Path(trust_root)
        self.artifacts_dir = self.cache_dir / "artifacts"
        self.index_path = self.cache_dir / "index.json"
        self.trust_artifacts_dir = self.trust_root / "artifacts"

    def _load_index(self) -> dict[str, str]:
        if not self.index_path.is_file():
            return {}
        data = strict_json_object(self.index_path.read_bytes(), str(self.index_path))
        return {str(k): str(v) for k, v in data.items()}

    def _save_index(self, index: dict[str, str]) -> None:
        atomic_write_json(self.index_path, dict(sorted(index.items())))

    def _artifact_path(self, artifact_id: str) -> Path:
        return self.artifacts_dir / f"{artifact_id}.json"

    def _trust_path(self, artifact_id: str) -> Path:
        return self.trust_artifacts_dir / f"{artifact_id}.sha256"

    def get(self, cache_key: str) -> BoardArtifactV2 | None:
        index = self._load_index()
        artifact_id = index.get(cache_key)
        if not artifact_id:
            return None
        art_path = self._artifact_path(artifact_id)
        trust_path = self._trust_path(artifact_id)
        if not art_path.is_file() or not trust_path.is_file():
            raise ConfirmationRequiredV2(
                "UNAPPROVED_ARTIFACT",
                str(art_path),
                f"增量缓存构件 {artifact_id} 缺少本地信任锚点或缓存文件",
            )
        raw = art_path.read_bytes()
        actual_sha = sha256_bytes(raw)
        approved = trust_path.read_bytes().decode("ascii", "replace").strip()
        require(
            actual_sha == approved,
            "UNAPPROVED_ARTIFACT",
            str(art_path),
            f"缓存构件 {artifact_id} 摘要 {actual_sha} 与本地信任锚点 {approved} 不一致",
        )
        obj = strict_json_object(raw, str(art_path))
        require(
            obj.get("artifact_id") == artifact_id,
            "UNAPPROVED_ARTIFACT",
            str(art_path),
            "缓存构件内部 artifact_id 与索引不一致",
        )
        return board_artifact_from_dict(obj, str(art_path))

    def put(self, cache_key: str, artifact: BoardArtifactV2) -> str:
        art_path = self._artifact_path(artifact.artifact_id)
        digest = atomic_write_json(art_path, artifact.to_dict(), sort_keys=True)
        trust_path = self._trust_path(artifact.artifact_id)
        atomic_write_bytes(trust_path, (digest + "\n").encode("ascii"))
        index = self._load_index()
        index[cache_key] = artifact.artifact_id
        self._save_index(index)
        return digest
