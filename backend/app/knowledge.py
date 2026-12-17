"""
Document store for the client's own reference data (order exports, policy tables).

Rewritten from the previous `rag_system.py`, which had three problems worth
naming:

  - It fabricated its answers. `_generate_analysis` emitted a "Key Insights"
    section that was really just chunk counts, and closed with a fixed sentence
    asserting the documents "contain relevant logistics data including order
    information, delivery status, tracking details" whether or not they did. That
    reads as analysis and is not, which is worse than returning nothing. This
    version returns the retrieved rows and says plainly what it did and did not
    find.
  - Metadata lived in a dict that was lost on restart while the vectors persisted,
    so after a restart the API reported zero documents over a full index. Metadata
    is now recovered from the collection itself.
  - It loaded the 90 MB embedding model twice at import, once of which was never
    used, and did it during startup so the server took minutes to become ready.
    Loading is now lazy and happens on first use.
"""

from __future__ import annotations

import csv
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from .config import Settings, get_settings

logger = logging.getLogger(__name__)

MAX_ROWS_PER_FILE = 50_000
ROWS_PER_CHUNK = 20


def _embedding_function() -> Any:
    """
    all-MiniLM-L6-v2, by whichever backend is installed.

    ONNX first: it is what `chromadb` brings with it, so it works on a clean
    `pip install -r requirements.txt`. sentence-transformers is used only if
    someone has deliberately installed it.
    """
    from chromadb.utils import embedding_functions

    try:
        return embedding_functions.ONNXMiniLM_L6_V2()
    except Exception as exc:  # noqa: BLE001 - fall back, but say what happened
        logger.warning("ONNX embedder unavailable (%s); trying sentence-transformers", exc)
        return embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name="all-MiniLM-L6-v2"
        )


class DocumentStore:
    """A Chroma-backed store for uploaded tabular and SQL reference files."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._collection: Any | None = None

    # ------------------------------------------------------------------ #
    # Lazy initialisation
    # ------------------------------------------------------------------ #

    @property
    def collection(self) -> Any:
        """
        The Chroma collection, created on first use.

        Importing chromadb and loading the embedding model costs seconds and
        ~90 MB, so a server that never receives an upload never pays for it, and
        startup is not blocked on a model download.

        The embedder is Chroma's bundled ONNX build of all-MiniLM-L6-v2. The
        previous version asked for the `sentence_transformers` build of the same
        model, which is not in requirements.txt and pulls in PyTorch -- so the
        first upload on a clean install raised ValueError instead of indexing
        anything. Same model, same vectors, ~2 GB less to install.
        """
        if self._collection is None:
            import chromadb

            self.settings.knowledge_db_dir.mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(path=str(self.settings.knowledge_db_dir))
            try:
                self._collection = client.get_or_create_collection(
                    name="logistics_documents",
                    embedding_function=_embedding_function(),
                    metadata={"description": "Client reference files uploaded for lookup"},
                )
            except ValueError as exc:
                # An index built with a different embedder cannot be queried with
                # this one: the vectors are not comparable. Say so, and say what
                # to do, rather than surfacing Chroma's internal message.
                if "embedding function" not in str(exc).lower():
                    raise
                raise RuntimeError(
                    f"The document index at {self.settings.knowledge_db_dir} was "
                    "built with a different embedding model, so its vectors cannot "
                    "be searched with the current one. Delete that directory and "
                    "re-upload the reference files to rebuild it."
                ) from exc
        return self._collection

    @property
    def is_initialised(self) -> bool:
        """True once the index has been touched, so /health need not build it."""
        return self._collection is not None

    # ------------------------------------------------------------------ #
    # Ingestion
    # ------------------------------------------------------------------ #

    def _add_chunks(
        self, document_id: str, file_name: str, file_type: str, chunks: list[str],
        extra: dict[str, Any],
    ) -> None:
        if not chunks:
            return
        uploaded_at = datetime.now(timezone.utc).isoformat()
        self.collection.add(
            documents=chunks,
            ids=[f"{document_id}::{i}" for i in range(len(chunks))],
            metadatas=[
                {
                    "document_id": document_id,
                    "file_name": file_name,
                    "file_type": file_type,
                    "chunk_index": i,
                    "chunk_total": len(chunks),
                    "uploaded_at": uploaded_at,
                    **extra,
                }
                for i in range(len(chunks))
            ],
        )

    @staticmethod
    def _frame_to_chunks(df: pd.DataFrame) -> list[str]:
        """
        Turn a table into retrievable text, keeping column names with the values.

        A bare row of values embeds poorly; "status: delayed | carrier: DPD" keeps
        the field name attached to the value, which is what a query mentions.
        """
        columns = [str(c) for c in df.columns]
        chunks: list[str] = []
        for start in range(0, len(df), ROWS_PER_CHUNK):
            block = df.iloc[start:start + ROWS_PER_CHUNK]
            lines = [f"Columns: {', '.join(columns)}"]
            for offset, (_, row) in enumerate(block.iterrows()):
                cells = " | ".join(
                    f"{col}: {row[col]}"
                    for col in df.columns
                    if pd.notna(row[col]) and str(row[col]).strip()
                )
                if cells:
                    lines.append(f"Row {start + offset + 1}: {cells}")
            if len(lines) > 1:
                chunks.append("\n".join(lines))
        return chunks

    async def ingest_table(self, path: Path, file_name: str, file_type: str) -> dict[str, Any]:
        """Load a CSV or Excel file into the index."""
        try:
            if file_type == "excel":
                df = pd.read_excel(path)
            else:
                # Let pandas sniff the separator, and never let a bad row abort
                # the whole upload.
                df = pd.read_csv(path, sep=None, engine="python", on_bad_lines="skip")
        except Exception as exc:  # noqa: BLE001 - reported to the caller
            logger.warning("Failed to parse %s: %s", file_name, exc)
            return {"success": False, "error": str(exc)[:300],
                    "message": f"Could not read {file_name}: {exc}"}

        if df.empty:
            return {"success": False, "message": f"{file_name} contains no rows."}

        truncated = False
        if len(df) > MAX_ROWS_PER_FILE:
            df = df.head(MAX_ROWS_PER_FILE)
            truncated = True

        document_id = f"{file_type}-{datetime.now(timezone.utc):%Y%m%d%H%M%S}-{abs(hash(file_name)) % 10**6}"
        chunks = self._frame_to_chunks(df)
        self._add_chunks(
            document_id, file_name, file_type, chunks,
            {"row_count": len(df), "column_count": len(df.columns),
             "columns": ", ".join(str(c) for c in df.columns)[:800]},
        )

        return {
            "success": True,
            "document_id": document_id,
            "file_name": file_name,
            "row_count": int(len(df)),
            "column_count": int(len(df.columns)),
            "columns": [str(c) for c in df.columns],
            "chunks_indexed": len(chunks),
            "truncated": truncated,
            "message": (
                f"Indexed {len(df)} rows and {len(df.columns)} columns from {file_name}"
                + (f" (truncated at {MAX_ROWS_PER_FILE} rows)" if truncated else "")
            ),
        }

    async def ingest_sql(self, path: Path, file_name: str) -> dict[str, Any]:
        """Index a .sql file by statement, so a query can retrieve one statement."""
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return {"success": False, "error": str(exc), "message": f"Could not read {file_name}"}

        statements = [s.strip() for s in text.split(";") if s.strip()]
        if not statements:
            return {"success": False, "message": f"{file_name} contains no SQL statements."}

        # Group statements so each chunk is substantial but still specific.
        chunks: list[str] = []
        buffer: list[str] = []
        for statement in statements:
            buffer.append(statement + ";")
            if sum(len(s) for s in buffer) > 1500:
                chunks.append("\n".join(buffer))
                buffer = []
        if buffer:
            chunks.append("\n".join(buffer))

        document_id = f"sql-{datetime.now(timezone.utc):%Y%m%d%H%M%S}-{abs(hash(file_name)) % 10**6}"
        self._add_chunks(
            document_id, file_name, "sql", chunks,
            {"statement_count": len(statements), "row_count": 0, "column_count": 0},
        )
        return {
            "success": True,
            "document_id": document_id,
            "file_name": file_name,
            "statement_count": len(statements),
            "chunks_indexed": len(chunks),
            "message": f"Indexed {len(statements)} SQL statements from {file_name}",
        }

    # ------------------------------------------------------------------ #
    # Retrieval
    # ------------------------------------------------------------------ #

    async def query(self, query: str, n_results: int = 5) -> dict[str, Any]:
        """
        Retrieve the closest chunks and report honestly on what came back.

        There is no generated "insight" here. The caller gets the matched rows,
        the files they came from, and a similarity for each, so a person can see
        whether the match is any good. An empty index says so.
        """
        if not query.strip():
            return {"success": False, "message": "The query is empty."}

        try:
            count = self.collection.count()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Document store unavailable")
            return {"success": False, "error": str(exc)[:300],
                    "message": "The document index could not be opened."}

        if count == 0:
            return {
                "success": True, "query": query, "matches": [], "total_matches": 0,
                "summary": "Nothing is indexed yet, so there is nothing to search. "
                           "Upload a CSV, Excel or SQL file first.",
            }

        try:
            raw = self.collection.query(
                query_texts=[query],
                n_results=min(n_results, count),
                include=["documents", "metadatas", "distances"],
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Query failed")
            return {"success": False, "error": str(exc)[:300], "message": "The search failed."}

        documents = (raw.get("documents") or [[]])[0]
        metadatas = (raw.get("metadatas") or [[]])[0]
        distances = (raw.get("distances") or [[]])[0]

        matches = []
        for i, document in enumerate(documents):
            metadata = metadatas[i] if i < len(metadatas) else {}
            distance = distances[i] if i < len(distances) else None
            matches.append({
                "content": document,
                "file_name": metadata.get("file_name"),
                "document_id": metadata.get("document_id"),
                "chunk_index": metadata.get("chunk_index"),
                # Cosine distance, so smaller is closer. Reported as-is rather
                # than dressed up as a confidence percentage.
                "distance": round(float(distance), 4) if distance is not None else None,
            })

        files = sorted({m["file_name"] for m in matches if m["file_name"]})
        closest = matches[0]["distance"] if matches else None
        summary = (
            f"Found {len(matches)} matching extracts"
            + (f" across {len(files)}: {', '.join(files)}." if files else ".")
            + (f" Closest match distance {closest}." if closest is not None else "")
        )
        if closest is not None and closest > 1.0:
            summary += (
                " The closest match is still distant, so treat this as a weak result"
                " rather than an answer."
            )

        return {
            "success": True, "query": query, "matches": matches,
            "total_matches": len(matches), "indexed_chunks": count, "summary": summary,
        }

    # ------------------------------------------------------------------ #
    # Management
    # ------------------------------------------------------------------ #

    def list_documents(self) -> list[dict[str, Any]]:
        """
        List indexed documents, recovered from the collection rather than memory.

        The previous version kept this in a dict, so after a restart it reported
        no documents while the index was still full.
        """
        try:
            if self.collection.count() == 0:
                return []
            records = self.collection.get(include=["metadatas"])
        except Exception as exc:  # noqa: BLE001
            logger.exception("Could not list documents")
            del exc
            return []

        by_document: dict[str, dict[str, Any]] = {}
        for metadata in records.get("metadatas") or []:
            document_id = metadata.get("document_id")
            if not document_id or document_id in by_document:
                continue
            by_document[document_id] = {
                "document_id": document_id,
                "file_name": metadata.get("file_name"),
                "file_type": metadata.get("file_type"),
                "row_count": metadata.get("row_count"),
                "column_count": metadata.get("column_count"),
                "columns": [
                    c.strip() for c in str(metadata.get("columns", "")).split(",") if c.strip()
                ],
                "chunk_total": metadata.get("chunk_total"),
                "uploaded_at": metadata.get("uploaded_at"),
            }
        return sorted(
            by_document.values(), key=lambda d: d.get("uploaded_at") or "", reverse=True
        )

    def delete_document(self, document_id: str) -> dict[str, Any]:
        try:
            existing = self.collection.get(where={"document_id": document_id}, include=[])
            if not existing.get("ids"):
                return {"success": False, "message": f"No document with id {document_id}."}
            self.collection.delete(where={"document_id": document_id})
            return {"success": True, "document_id": document_id,
                    "chunks_removed": len(existing["ids"]),
                    "message": f"Removed {document_id} from the index."}
        except Exception as exc:  # noqa: BLE001
            logger.exception("Delete failed for %s", document_id)
            return {"success": False, "error": str(exc)[:300], "message": "Delete failed."}

    def stats(self) -> dict[str, Any]:
        if not self.is_initialised:
            return {"initialised": False, "indexed_chunks": 0, "documents": 0}
        try:
            return {
                "initialised": True,
                "indexed_chunks": self.collection.count(),
                "documents": len(self.list_documents()),
            }
        except Exception as exc:  # noqa: BLE001
            return {"initialised": True, "error": str(exc)[:200]}


def sniff_file_type(file_name: str) -> str | None:
    """Map a filename to a supported type, or None if we do not handle it."""
    suffix = Path(file_name).suffix.lower().lstrip(".")
    if suffix in ("xlsx", "xls", "xlsm"):
        return "excel"
    if suffix in ("csv", "tsv"):
        return "csv"
    if suffix == "sql":
        return "sql"
    return None


def preview_csv_columns(path: Path, limit: int = 20) -> list[str]:
    """Read just the header, for a cheap preview without loading the file."""
    try:
        with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
            header = next(csv.reader(handle), [])
        return [h.strip() for h in header][:limit]
    except (OSError, StopIteration):
        return []
