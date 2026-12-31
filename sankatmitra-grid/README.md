# sankatmitra-grid

Monorepo for **SankatMitra** (Chakravyuh 2.0, PS ID: `GITACVPS003`) — a deterministic multi-agent emergency response optimization system.

See [../SPEC.md](../SPEC.md) and [../AGENTS.md](../AGENTS.md) for system invariants, reason codes, and architecture rules.

## Structure

- `scenarios/` — Deterministic JSON seeds:
  - `flood_hospital_surge.json`
  - `industrial_fire_gridlock.json`
  - `collapse_drone_recon.json`
- `backend/` — Python, FastAPI, Pydantic v2, NetworkX, pytest, WebSocket (`/ws/sim`) & SSE (`/api/sim/stream`).
- `frontend/` — React, TypeScript, Vite, Tailwind CSS, interactive SVG graph canvas.

## Quickstart

### Backend

```powershell
cd sankatmitra-grid/backend
pip install -r requirements.txt
python run_seed.py --scenario all --verify-determinism
pytest
uvicorn app.main:app --reload --port 8000
```

### Frontend

```powershell
cd sankatmitra-grid/frontend
npm install
npm run dev
```

Open `http://localhost:5173`. The Vite dev server proxies `/api` and `/ws` to `http://127.0.0.1:8000`.
