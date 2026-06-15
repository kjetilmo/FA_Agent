# Vendored frontend assets

Static assets inlined into generator outputs. Don't edit by hand —
re-download from upstream when refreshing.

| File | Source | Version | Licence |
| --- | --- | --- | --- |
| `cytoscape.min.js` | <https://unpkg.com/cytoscape@3.30.2/dist/cytoscape.min.js> | 3.30.2 | MIT |

Used by:

- `src/fabot/tools/topology_plotter.py` — inlined into the generated
  `topology.html` viewer (drag to reposition nodes, save layout
  back to `topology.layout.json`).

To refresh:

```powershell
Invoke-WebRequest `
  -Uri 'https://unpkg.com/cytoscape@<version>/dist/cytoscape.min.js' `
  -OutFile 'scripts\_assets\cytoscape.min.js'
```

Update the version column above when bumping.
