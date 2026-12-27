"""Operator-pinned Neutrino TRTC v4 CUDA runtime support."""

from hashlib import sha256
from pathlib import Path
from struct import Struct


ADAPTER = "neutrino-trtc-v4"
MODEL_ID = "FermionResearch/Neutrino-8B"
CONTAINER = "neutrino-8b_v4.bin"
_HEADER = Struct("<Iii9i2fi")


def checkpoint_configuration(snapshot, config):
    """Read dimensions from the already digest-checked TRTC container."""
    if (config.get("model_type"), config.get("container")) != ("trtc_v4", CONTAINER):
        raise ValueError("Neutrino requires the pinned container beside its config")
    with (snapshot / CONTAINER).open("rb") as stream:
        raw = stream.read(_HEADER.size)
    if len(raw) != _HEADER.size:
        raise ValueError("Neutrino TRTC header is incomplete")
    magic, version, arch, layers, hidden, heads, kv_heads, head_dim, rotary, intermediate, vocab, context, eps, theta, embeddings = (
        _HEADER.unpack(raw)
    )
    if ((magic, version, arch) != (0x43545254, 4, 3) or embeddings not in (1, 2)
            or min(layers, hidden, heads, kv_heads, head_dim, rotary, intermediate, vocab, context) <= 0
            or heads % kv_heads or head_dim * heads != hidden or rotary > head_dim
            or not 0 < eps < 1 or not 0 < theta < float("inf")):
        raise ValueError("Neutrino TRTC header has unsupported architecture dimensions")
    return {**config, "model_type": "qwen3", "hidden_size": hidden, "max_position_embeddings": context,
            "num_hidden_layers": layers, "num_attention_heads": heads, "vocab_size": vocab}


def accelerator_available():
    try:
        import torch

        return torch.cuda.is_available() and torch.cuda.is_bf16_supported(including_emulation=False)
    except (ImportError, OSError, RuntimeError):
        return False


def runtime_binding():
    import torch

    if not accelerator_available():
        raise ValueError("Neutrino requires CUDA with native bfloat16")
    try:
        import fermion

        loader = fermion.language_model_loader()
        loader_path = Path(loader.__file__)
        files = {
            name: sha256((loader_path.parent / name).read_bytes()).hexdigest()
            for name in (loader_path.name, "modules.py")
        }
    except (ImportError, OSError, AttributeError, TypeError) as exc:
        raise ValueError("The local Fermion TRTC v4 loader is unavailable") from exc
    device = torch.cuda.get_device_properties(0)
    return {"loader_version": fermion.VERSION, "loader_files": files, "cuda": torch.version.cuda,
            "device_name": device.name, "device_memory_bytes": device.total_memory,
            "compute_capability": [device.major, device.minor]}


def cap_worker_memory(max_memory_mb):
    import torch

    limit = max_memory_mb * 1024 * 1024
    total = torch.cuda.get_device_properties(0).total_memory
    torch.cuda.set_per_process_memory_fraction(min(1.0, limit / total), 0)
