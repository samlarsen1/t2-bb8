"""Harvest Trading212 instruments and exchanges into a data folder.

Each run downloads and checks everything first, then replaces the previous run's files::

    instruments.json   # every API attribute + exchangeId/exchangeName, sorted by ticker
    exchanges.json     # exchange summary with instrument counts
    manifest.json      # run metadata and counts
    last-run.txt       # UTC timestamp of the run, replaced last (only on success)

Only files with those names are replaced, so other files in ``data_dir`` are left alone.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import structlog
from pydantic import ValidationError

from .models import Exchange, TradeableInstrument
from .storage import to_json, write_files

log = structlog.get_logger(__name__)

INSTRUMENTS_FILE = "instruments.json"
EXCHANGES_FILE = "exchanges.json"
MANIFEST_FILE = "manifest.json"
LAST_RUN_FILE = "last-run.txt"
OUTPUT_FILES = (INSTRUMENTS_FILE, EXCHANGES_FILE, MANIFEST_FILE, LAST_RUN_FILE)


class EmptyHarvestError(Exception):
    """The API answered, but with no usable instruments or no exchanges."""


class MetadataSource(Protocol):
    """Anything that can supply raw Trading212 metadata (the client, or a test fake)."""

    def get_instruments_raw(self) -> list[dict[str, Any]]: ...

    def get_exchanges_raw(self) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class HarvestResult:
    """Summary of a harvest run.

    Attributes:
        harvested_at: UTC time the run started.
        instrument_count: Instruments written.
        exchange_count: Exchanges written.
        invalid_instruments: Raw instruments that failed validation and were skipped.
        unmatched_schedules: Instruments whose working schedule matched no exchange.
        duplicate_tickers: Tickers that appeared more than once in the API response.
        removed_files: Previous output files replaced, plus leftover temp files deleted.
    """

    harvested_at: datetime
    instrument_count: int
    exchange_count: int
    invalid_instruments: int
    unmatched_schedules: int
    duplicate_tickers: int
    removed_files: int


def _is_output(name: str) -> bool:
    # Exact output names, plus temp files left behind by an interrupted write of one.
    return name in OUTPUT_FILES or any(
        name.startswith(f".{output}.") and name.endswith(".tmp") for output in OUTPUT_FILES
    )


def previous_outputs(data_dir: Path) -> list[Path]:
    """Find earlier harvest outputs in ``data_dir``.

    Only regular files named like the harvester's outputs (and temp files from an interrupted
    write of them) count; symlinks, directories and other files don't.

    Args:
        data_dir: Output directory; may be missing.

    Returns:
        The matching paths, sorted.

    Raises:
        OSError: If the directory can't be read.
    """
    if not data_dir.is_dir():
        return []
    return [
        path
        for path in sorted(data_dir.iterdir())
        if _is_output(path.name) and path.is_file() and not path.is_symlink()
    ]


def _schedule_index(exchanges: list[Exchange]) -> dict[int, Exchange]:
    index: dict[int, Exchange] = {}
    for exchange in exchanges:
        for schedule in exchange.working_schedules:
            if schedule.id in index and index[schedule.id].id != exchange.id:
                log.warning(
                    "schedule_shared_by_exchanges",
                    schedule_id=schedule.id,
                    exchanges=[index[schedule.id].id, exchange.id],
                )
                continue
            index[schedule.id] = exchange
    return index


def _validate_instruments(
    raw: list[dict[str, Any]],
) -> tuple[list[tuple[TradeableInstrument, dict[str, Any]]], int]:
    valid: list[tuple[TradeableInstrument, dict[str, Any]]] = []
    invalid = 0
    for position, item in enumerate(raw):
        try:
            valid.append((TradeableInstrument.model_validate(item), item))
        except ValidationError as exc:
            invalid += 1
            log.warning(
                "instrument_invalid",
                index=position,
                ticker=item.get("ticker"),
                fields=sorted({".".join(map(str, err["loc"])) for err in exc.errors()}),
            )
    return valid, invalid


def build_records(
    raw_instruments: list[dict[str, Any]], raw_exchanges: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """Validate and enrich raw payloads.

    Each instrument record keeps every attribute the API returned (original camelCase keys)
    plus ``exchangeId`` and ``exchangeName`` joined via ``workingScheduleId``.

    Args:
        raw_instruments: Raw ``/metadata/instruments`` payload.
        raw_exchanges: Raw ``/metadata/exchanges`` payload.

    Returns:
        Instrument records sorted by ticker, exchange summaries sorted by id, and counts of
        ``invalid_instruments``, ``unmatched_schedules`` and ``duplicate_tickers``.

    Raises:
        pydantic.ValidationError: If an exchange is malformed; without valid exchanges the
            instrument-to-exchange join can't be trusted.
    """
    exchanges = [Exchange.model_validate(item) for item in raw_exchanges]
    by_schedule = _schedule_index(exchanges)
    instruments, invalid = _validate_instruments(raw_instruments)

    records: list[dict[str, Any]] = []
    per_exchange: Counter[int] = Counter()
    unmatched = 0
    for instrument, raw in instruments:
        exchange = (
            by_schedule.get(instrument.working_schedule_id)
            if instrument.working_schedule_id is not None
            else None
        )
        if exchange is None:
            unmatched += 1
        else:
            per_exchange[exchange.id] += 1
        records.append(
            {
                **raw,
                "exchangeId": exchange.id if exchange else None,
                "exchangeName": exchange.name if exchange else None,
            }
        )
    records.sort(key=lambda record: str(record["ticker"]))

    ticker_counts = Counter(str(record["ticker"]) for record in records)
    duplicates = sum(1 for count in ticker_counts.values() if count > 1)
    if duplicates:
        log.warning("duplicate_tickers", count=duplicates)
    if unmatched:
        log.warning("instruments_without_exchange", count=unmatched)

    exchange_summaries = [
        {
            "id": exchange.id,
            "name": exchange.name,
            "workingScheduleIds": sorted(s.id for s in exchange.working_schedules),
            "instrumentCount": per_exchange[exchange.id],
        }
        for exchange in sorted(exchanges, key=lambda e: e.id)
    ]
    counts = {
        "invalid_instruments": invalid,
        "unmatched_schedules": unmatched,
        "duplicate_tickers": duplicates,
    }
    return records, exchange_summaries, counts


def last_run(data_dir: Path) -> datetime | None:
    """When the last successful harvest into ``data_dir`` finished, or ``None`` if unknown.

    A missing or unreadable ``last-run.txt`` counts as unknown, so it never blocks a harvest.
    """
    try:
        text = (data_dir / LAST_RUN_FILE).read_text().strip()
        stamp = datetime.fromisoformat(text)
    except (OSError, ValueError):
        return None
    if stamp.tzinfo is None:
        return None
    return stamp.astimezone(UTC)


def harvest(
    source: MetadataSource,
    data_dir: Path,
    base_url: str,
    now: datetime | None = None,
) -> HarvestResult:
    """Fetch and check instruments and exchanges, then replace the outputs in ``data_dir``.

    Nothing is replaced until everything is fetched, checked and written to temp files, so a
    failed download, a bad or empty answer, or a full disk leaves the previous outputs as they
    were. ``last-run.txt`` is replaced last, so it always holds the last successful run.

    Args:
        source: Metadata source, normally a :class:`~t2bb8.client.Trading212Client`.
        data_dir: Output directory; created if missing.
        base_url: Trading212 base URL, recorded in the manifest.
        now: Run timestamp; defaults to the current UTC time.

    Returns:
        A summary of the run.

    Raises:
        Trading212Error: If the API calls fail.
        pydantic.ValidationError: If the exchange payload is malformed.
        EmptyHarvestError: If there are no valid instruments or no exchanges.
        OSError: If files can't be deleted or written.
    """
    harvested_at = (now or datetime.now(UTC)).astimezone(UTC)

    log.info("fetching_instruments")
    raw_instruments = source.get_instruments_raw()
    log.info("fetching_exchanges", instruments=len(raw_instruments))
    raw_exchanges = source.get_exchanges_raw()

    records, exchange_summaries, counts = build_records(raw_instruments, raw_exchanges)
    if not records:
        raise EmptyHarvestError("Trading212 returned no valid instruments")
    if not exchange_summaries:
        raise EmptyHarvestError("Trading212 returned no exchanges")

    previous = previous_outputs(data_dir)
    leftovers = [path for path in previous if path.name not in OUTPUT_FILES]
    for path in leftovers:
        path.unlink()
    if leftovers:
        log.info("removed_leftover_files", files=[p.name for p in leftovers])

    result = HarvestResult(
        harvested_at=harvested_at,
        instrument_count=len(records),
        exchange_count=len(exchange_summaries),
        removed_files=len(previous),
        **counts,
    )
    type_counts = Counter(str(record.get("type")) for record in records)
    manifest = {
        "harvestedAt": harvested_at.isoformat(),
        "baseUrl": base_url,
        "instrumentCount": result.instrument_count,
        "exchangeCount": result.exchange_count,
        "rawInstrumentCount": len(raw_instruments),
        "invalidInstruments": result.invalid_instruments,
        "unmatchedSchedules": result.unmatched_schedules,
        "duplicateTickers": result.duplicate_tickers,
        "instrumentTypes": dict(sorted(type_counts.items())),
    }
    write_files(
        data_dir,
        {
            INSTRUMENTS_FILE: to_json(records),
            EXCHANGES_FILE: to_json(exchange_summaries),
            MANIFEST_FILE: to_json(manifest),
            LAST_RUN_FILE: f"{harvested_at.isoformat()}\n",  # last: it marks a complete harvest
        },
    )

    log.info(
        "harvest_complete",
        instruments=result.instrument_count,
        exchanges=result.exchange_count,
        invalid=result.invalid_instruments,
        unmatched=result.unmatched_schedules,
        data_dir=str(data_dir),
    )
    return result
