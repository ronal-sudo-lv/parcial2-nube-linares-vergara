# Diagramas fuente editables

| Diagrama | Mermaid | PlantUML | draw.io | PNG |
|---|---|---|---|---|
| C4 Nivel 1 — Contexto | `c4-nivel1-contexto.mmd` | `.puml` | `.drawio` | `png/` |
| C4 Nivel 2 — Contenedores | `c4-nivel2-contenedores.mmd` | `.puml` | `.drawio` | `png/` |
| Secuencia — flujo feliz | `secuencia-flujo-feliz.mmd` | `.puml` | `.drawio` | `png/` |
| Secuencia — falla y resiliencia | `secuencia-flujo-falla.mmd` | `.puml` | `.drawio` | `png/` |
| DER (`pedidos_schema`, `pagos_schema`) | `der-esquemas.mmd` | `.puml` | `.drawio` | `png/` |

- **Mermaid:** pegar en <https://mermaid.live> o `mmdc -i archivo.mmd -o archivo.png`.
- **PlantUML:** `plantuml archivo.puml` o el visor de VS Code.
- **draw.io:** abrir el `.drawio` en <https://app.diagrams.net> (Archivo → Abrir) o con la extensión de VS Code.
- `infra/init-schemas.sql` solo crea roles y esquemas; las tablas del DER las crean los servicios al arrancar (`database.py`).
