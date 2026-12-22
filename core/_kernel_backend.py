"""Select one backend for meshing and scoring during the wheel rollout."""

try:
    import lumina_kernels as kernels
except ModuleNotFoundError as error:
    if error.name != "lumina_kernels":
        raise
    from core import _numba_kernels as kernels
