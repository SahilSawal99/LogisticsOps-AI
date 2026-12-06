# Logistics AI Triage Agent

Production-grade AI Customer Support & Logistics Triage Agent with modern 2027 Agentic UX patterns.

## Architecture

- **Backend**: Python 3.11+ FastAPI with SSE streaming, LangGraph-style agent state management, deterministic tool execution, and Human-in-the-Loop (HITL) approval gates
- **Frontend**: React 18 + TypeScript + Tailwind CSS with modern agentic workspace design, real-time streaming UI, and structured response cards

## Quick Start

### Backend Setup

```bash
cd backend
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

### Frontend Setup

```bash
cd frontend
npm install
npm run dev
```

### Access

- Frontend: http://localhost:3000
- Backend API: http://localhost:8000
- API Docs: http://localhost:8000/docs

## Features

### Agent Capabilities

- Real-time SSE streaming of agent thoughts and tool execution
- Batch ingestion & clustering of 2,000+ logistics complaints
- Root-cause classification: Tracking Delays, Missing Delivery, Damaged Goods, Address Issues, Billing
- Deterministic tools: `get_order_status`, `search_policy_docs`, `draft_customer_reply`, `request_human_approval`
- Human-in-the-Loop approval gates for values greater than $50 or severe sentiment

### Frontend Workspace

- Collapsible left panel with triage overview and ticket queue
- Live agent stream with collapsible reasoning & tool execution steps
- Structured UI cards for evidence, reply drafts, and approval gates
- Executive client note generator with automation vs. human review breakdown

## Project Structure

```text
.
├── backend/
│   ├── app/
│   │   ├── main.py          # FastAPI application
│   │   ├── agent.py         # Logistics agent logic
│   │   ├── tools.py         # Deterministic tool implementations
│   │   ├── schemas.py       # Pydantic type definitions
│   │   └── seed_data.py     # Complaint ticket generation
│   ├── requirements.txt
│   └── .env.example
└── frontend/
    ├── src/
    │   ├── App.tsx          # Main agent workspace
    │   ├── types.ts         # TypeScript definitions
    │   └── main.tsx
    └── package.json
```