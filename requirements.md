# Requirements

FA Bot v2 dependencies organized by category.

## Core Dependencies

Required for basic FA Bot operation:

| Package | Version | Purpose |
|---------|---------|---------|
| numpy | ≥2.0 | Numerical computing |
| scipy | ≥1.13 | Scientific computing utilities |
| scikit-learn | ≥1.4 | Machine learning, Gaussian processes |
| pandas | ≥2.0 | Data manipulation and analysis |
| pydantic | ≥2.6 | Data validation and schema definition |
| matplotlib | ≥3.8 | Plotting and visualization |
| pyzmq | ≥26.0 | ZeroMQ bindings for OLGA streaming/transient control |

**Python:** ≥3.11

## Development Dependencies

Optional, for development and testing:

| Package | Version | Purpose |
|---------|---------|---------|
| pytest | ≥8.0 | Unit testing framework |
| ruff | ≥0.4 | Linting and code formatting |
| mypy | ≥1.10 | Static type checking |

Install with: `pip install fabot[dev]`

## MCP Server Dependencies

Optional, for Model Context Protocol server:

| Package | Version | Purpose |
|---------|---------|---------|
| mcp | ≥1.0 | MCP SDK for tool exposure |

Install with: `pip install fabot[mcp]`

## Dashboard Dependencies

Optional, for the web-based dashboard:

| Package | Version | Purpose |
|---------|---------|---------|
| fastapi | ≥0.110 | Web framework |
| uvicorn[standard] | ≥0.27 | ASGI server |
| jinja2 | ≥3.1 | Template rendering |
| markdown | ≥3.6 | Markdown parsing |
| bleach | ≥6.1 | HTML sanitization |
| psutil | ≥5.9 | Process and system utilities |

Install with: `pip install fabot[dashboard]`

## Documentation Dependencies

Optional, for building documentation:

| Package | Version | Purpose |
|---------|---------|---------|
| mkdocs | ≥1.6 | Documentation site generator |
| mkdocs-material | ≥9.5 | Material theme for MkDocs |
| pymdown-extensions | ≥10.7 | Markdown extensions |

Install with: `pip install fabot[docs]`

## Installation

Install FA Bot with all optional dependencies:

```bash
pip install -e ".[dev,mcp,dashboard,docs]"
```

Or install only what you need from the optional groups above.

## External Runtime Requirements

- **OLGA 2025.1.2**: Flow assurance simulator (installed separately)
  - `opi.exe`: Batch execution driver
  - `OlgaIntSim-2025.1.2.exe`: Interactive simulation server
- **License Server**: `SLBSLS_LICENSE_FILE` environment variable configured
