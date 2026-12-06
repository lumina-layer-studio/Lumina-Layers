# Lumina Studio Context Map

Use these current implementation and maintenance entry points for the affected workflow.

| Topic | Implementation | Reference |
| --- | --- | --- |
| Converter edits, previews and generation | [Converter state](frontend/src/stores/converter/), [API routes](api/routers/converter/) | [Pipeline architecture](docs/pipeline-architecture.md) |
| Native SVG and print geometry | [Vector pipeline](core/pipeline/vector_branch.py) | [3MF export](docs/3mf-metadata-export.md) |
| Model-surface selection and generation | [Model-surface UI](frontend/src/components/modelSurface/) | [Visual design](DESIGN.md) |
| Workshop modules and desktop integration | [Workshop core](core/workshop/), [frontend](frontend/src/workshop/) | [Electron architecture](docs/electron-integration.md) |
| Machine identity and native configuration | [Machine adapters](tools/machine_adapter/) | [Maintenance guide](docs/machine-adapter-v2-maintenance.md) |
| Resource catalogs and distribution | [Resource core](core/public_resources.py) | [Distribution boundaries](docs/resource-distribution.md) |

For supported launch and deployment paths, read [Runtime support](docs/runtime-support.md).
For verification commands, read [Test operations](docs/test_operations.md).
