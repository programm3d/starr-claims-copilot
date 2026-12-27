"""The steps that take a claim from its files to a recommendation.

download -> classify -> extract -> policy_lookup -> decide. Each step reads what the one before
saved, does its slow work without a transaction, and saves everything at once with the next job.
"""

import logging
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import partial
from time import monotonic, sleep
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from app.audit.log import record
from app.core_adapter import policies
from app.core_adapter.client import CoreClient, CorePolicy
from app.core_adapter.faults import CoreError
from app.db.models import (
    BillLine,
    Claim,
    ClaimStatus,
    Confidence,
    Document,
    ExtractedField,
    Page,
    PolicyRecord,
    Run,
    RunStatus,
)
from app.extraction import items, ocr, parse, vision
from app.extraction.classify import classify
from app.extraction.extract import Extracted, PageInput, extract
from app.extraction.files import Image, UnreadableFile, page_count, sniff, to_jpeg
from app.extraction.files import page as page_image
from app.extraction.reconcile import Value
from app.jobs import decision
from app.jobs.explain import explain
from app.jobs.facts import Facts, PolicySource, PolicyUsed, Problem
from app.jobs.fetch import SECONDS, Blocked, Unreachable, fetch, file_name
from app.jobs.queue import LeasedJob, enqueue
from app.jobs.runner import Done, Step
from app.llm.base import Llm
from app.rules.ruleset import latest_ruleset
from app.storage import Storage, StorageFull

log = logging.getLogger(__name__)

DOWNLOAD, CLASSIFY, EXTRACT = "download", "classify", "extract"
POLICY, DECIDE, RECHECK, EXPLAIN = "policy_lookup", "decide", "recheck", "explain"

DOWNLOADS_AT_ONCE = 5
DOWNLOAD_PAUSES = (1.0, 3.0)
"""Waits between tries, so three tries for each file."""
DOWNLOAD_SECONDS = 240.0
"""For all files of a claim together. Forty slow servers must not hold a thread for an hour."""
READING_SECONDS = 1800.0
"""OCR reads one page at a time for all claims, so a long claim among others can take a while."""
POLICY_SECONDS = 90.0
MAX_PAGES = 100
OUTPUTS = ("patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed")


@dataclass(frozen=True)
class Pipeline:
    engine: Engine
    storage: Storage
    llm: Llm | None
    core: CoreClient | None
    allow_private_downloads: bool = False
    pauses: tuple[float, ...] = DOWNLOAD_PAUSES
    policy_seconds: float = POLICY_SECONDS

    def steps(self) -> dict[str, Step]:
        return {
            DOWNLOAD: Step(self.download, _failed),
            CLASSIFY: Step(self.classify, _unread, READING_SECONDS),
            EXTRACT: Step(self.extract, _unread, READING_SECONDS),
            POLICY: Step(self.policy_lookup, _no_policy),
            DECIDE: Step(self.decide, decision.give_up),
            RECHECK: Step(self.recheck),
            EXPLAIN: Step(partial(explain, self.engine, self.llm)),
        }

    def download(self, job: LeasedJob) -> Done:
        urls = self._start(job).file_urls
        get = partial(self._download_one, give_up_at=monotonic() + DOWNLOAD_SECONDS)
        with ThreadPoolExecutor(DOWNLOADS_AT_ONCE) as pool:
            files = list(pool.map(get, urls))

        def save(session: Session) -> None:
            run = _run(session, job)
            for position, (url, file) in enumerate(zip(urls, files, strict=True), 1):
                if isinstance(file, Problem):
                    _add_problem(run, _numbered(file, position))
                    continue
                key, mime = file
                session.add(
                    Document(
                        run_id=run.id,
                        position=position,
                        sha256=key,
                        storage_key=key,
                        original_name=file_name(url),
                        mime=mime,
                    )
                )
            if all(isinstance(file, Problem) for file in files):
                _fail(session, run, "None of the files could be downloaded and read.")
            else:
                _next(session, CLASSIFY, job)

        return Done(save)

    def _download_one(self, url: str, give_up_at: float) -> tuple[str, str] | Problem:
        for pause in (*self.pauses, None):
            left = give_up_at - monotonic()
            try:
                if left <= 0:
                    raise Blocked("the files of this claim took too long")
                private = self.allow_private_downloads
                data = fetch(url, allow_private=private, seconds=min(SECONDS, left))
                mime = sniff(data)  # first, so that only files we can use are kept
                return self.storage.put(data), mime
            except UnreadableFile as exc:
                return Problem(code="file_unreadable", message=f"could not be read: {exc}.")
            except StorageFull as exc:
                return Problem(code="file_unreachable", message=f"could not be kept: {exc}.")
            except Unreachable as exc:
                if pause is None or isinstance(exc, Blocked):
                    return Problem(
                        code="file_unreachable", message=f"could not be downloaded: {exc}."
                    )
                sleep(pause)
        raise AssertionError("unreachable")

    def classify(self, job: LeasedJob) -> Done:
        """Turns files into pages, reads their words and sorts them."""
        self._start(job)
        pages: list[Page] = []
        problems = []
        for document in self._documents(job):
            data = self.storage.get(document.storage_key)
            damaged = partial(_unreadable, document.position)
            try:
                count = page_count(data)
            except UnreadableFile as exc:
                problems.append(damaged(exc))
                continue
            for number in range(1, count + 1):
                if len(pages) == MAX_PAGES:
                    break
                try:
                    image = page_image(data, number)
                except UnreadableFile as exc:  # the other pages may still be fine
                    problems.append(damaged(exc))
                    continue
                try:
                    text = ocr.read(image)
                except Exception as exc:
                    if job.attempt < job.max_attempts:
                        raise
                    # It is this page, not a passing problem. The other pages may still be fine.
                    reason = f"page {number} broke the reader: {type(exc).__name__}"
                    problems.append(damaged(UnreadableFile(reason)))
                    continue
                pages.append(
                    Page(
                        document_id=document.id,
                        page_no=number,
                        doc_type=classify(text.text),
                        width=image.shape[1],
                        height=image.shape[0],
                        image_key=self.storage.put(to_jpeg(image)),
                        ocr_words=[[w.text, list(w.box), w.confidence, w.line] for w in text.words],
                        quarter_turns=text.quarter_turns,
                        tilt=text.tilt,
                    )
                )
            else:
                continue
            problems.append(
                Problem(code="too_many_pages", message=f"Only {MAX_PAGES} pages were read.")
            )
            break

        def save(session: Session) -> None:
            run = _run(session, job)
            for problem in problems:
                _add_problem(run, problem)
            session.add_all(pages)
            if pages:
                _next(session, EXTRACT, job)
            else:
                _fail(session, run, "None of the files could be read.")

        return Done(save)

    def extract(self, job: LeasedJob) -> Done:
        policy_number = self._start(job).policy_number
        inputs = []
        with Session(self.engine) as session:
            rows = session.execute(
                select(Page, Document)
                .join(Document, Page.document_id == Document.id)
                .where(Document.run_id == job.run_id)
                .order_by(Document.position, Page.page_no)
            ).all()
        for page, document in rows:
            # Loaded when it is needed and then dropped: a hundred pages do not fit in memory.
            load = partial(self._page_image, document.storage_key, page.page_no)
            inputs.append(PageInput(str(page.id), load, _page_text(page)))
        done = extract(policy_number, inputs, self.llm)
        return Done(partial(_save_extraction, job=job, done=done), done.cost_inr)

    def _page_image(self, key: str, number: int) -> Image:
        return page_image(self.storage.get(key), number)

    def policy_lookup(self, job: LeasedJob) -> Done:
        number = self._start(job).policy_number
        with Session(self.engine) as session:
            copy = policies.cached(session, number)
        if copy:
            return Done(partial(_save_policy, job=job, used=_from_copy(copy)))
        try:
            if self.core is None:
                raise CoreError("the core's address is not set")
            fresh = self.core.get_policy(number, within=self.policy_seconds)
            used = _from_core(fresh)
        except CoreError as exc:
            return Done(partial(_save_policy_without_core, job=job, error=str(exc)))

        def save(session: Session) -> None:
            policies.save(session, fresh)
            _save_policy(session, job=job, used=used)

        return Done(save)

    def decide(self, job: LeasedJob) -> Done:
        self._start(job)
        return Done(partial(decision.decide, run_id=_run_id(job), explain=self.llm is not None))

    def recheck(self, job: LeasedJob) -> Done:
        return Done(partial(decision.recheck, run_id=_run_id(job), explain=self.llm is not None))

    def _start(self, job: LeasedJob) -> "_Started":
        """Shows progress. The only write outside `save`: repeating it changes nothing."""
        with Session(self.engine) as session, session.begin():
            run = _run(session, job)
            claim = session.get_one(Claim, run.claim_id)
            session.execute(
                update(Run)
                .where(Run.id == run.id, Run.status.in_([RunStatus.QUEUED, RunStatus.PROCESSING]))
                .values(status=RunStatus.PROCESSING, step=job.step)
            )
            if decision.is_current(session, run):
                session.execute(
                    update(Claim)
                    .where(Claim.id == claim.id, Claim.status == ClaimStatus.QUEUED)
                    .values(status=ClaimStatus.PROCESSING)
                )
            return _Started(claim.policy_number, tuple(run.file_urls))

    def _documents(self, job: LeasedJob) -> Sequence[Document]:
        with Session(self.engine) as session:
            return session.scalars(
                select(Document).where(Document.run_id == job.run_id).order_by(Document.position)
            ).all()


@dataclass(frozen=True)
class _Started:
    policy_number: str
    file_urls: tuple[str, ...]


def _run_id(job: LeasedJob) -> UUID:
    if job.run_id is None:
        raise ValueError("this job has no run")
    return job.run_id


def _run(session: Session, job: LeasedJob) -> Run:
    return session.get_one(Run, _run_id(job))


def _next(session: Session, step: str, job: LeasedJob) -> None:
    enqueue(session, step, claim_id=job.claim_id, run_id=job.run_id, max_attempts=3)


def _add_problem(run: Run, problem: Problem) -> None:
    run.problems = [*run.problems, problem.model_dump(mode="json")]


def _unreadable(position: int, exc: UnreadableFile) -> Problem:
    problem = Problem(code="file_unreadable", message=f"could not be read: {exc}.")
    return _numbered(problem, position)


def _numbered(problem: Problem, position: int) -> Problem:
    return problem.model_copy(update={"message": f"File {position} {problem.message}"})


def _page_text(page: Page) -> ocr.PageText:
    words = tuple(
        ocr.Word(text, ocr.Box(*box), confidence, line)
        for text, box, confidence, line in page.ocr_words or []
    )
    return ocr.PageText(words, page.quarter_turns, page.tilt)


# Giving up


def _fail(session: Session, run: Run, error: str) -> None:
    """Only for claims with nothing to read. All others end `ready`."""
    run.status, run.error, run.ready_at = RunStatus.FAILED, error, func.now()
    if decision.is_current(session, run):
        session.get_one(Claim, run.claim_id).status = ClaimStatus.FAILED
    record(session, "claim.failed", claim_id=run.claim_id, after={"run": run.number, "why": error})


def _failed(session: Session, job: LeasedJob, _error: str) -> None:
    _fail(session, _run(session, job), "The files could not be downloaded.")


def _unread(session: Session, job: LeasedJob, _error: str) -> None:
    """The files exist, so an officer can still read them."""
    run = _run(session, job)
    _add_problem(
        run,
        Problem(code="reading_failed", message="The documents could not be read automatically."),
    )
    run.facts = Facts().model_dump(mode="json")
    _next(session, POLICY, job)


def _no_policy(session: Session, job: LeasedJob, error: str) -> None:
    _save_policy_without_core(session, job=job, error=error.split(":")[0])


# Saving what was read


def _save_extraction(session: Session, *, job: LeasedJob, done: Extracted) -> None:
    run, found = _run(session, job), done.result
    for page_id, doc_type in found.doc_types.items():
        session.get_one(Page, UUID(page_id)).doc_type = doc_type
    best = _best_of_each(found.values)
    session.add_all(
        ExtractedField(
            run_id=run.id,
            name=value.name,
            value=as_text(value),
            raw_text=value.text,
            page_id=UUID(value.page_id),
            bbox=list(value.box) if value.box else None,
            confidence=value.confidence,
            method=value.method,
            # The step `decide` chooses the values that the result shows.
            chosen=value is best[value.name] and value.name not in OUTPUTS,
        )
        for value in found.values
    )
    lines = [line for bill in found.bills for line in bill.lines]
    session.add_all(
        BillLine(
            run_id=run.id,
            position=position,
            page_id=UUID(line.page_id),
            bbox=list(line.box) if line.box else None,
            description=line.description,
            category=line.category,
            amount=line.amount,
            confidence=line.confidence,
        )
        for position, line in enumerate(lines, 1)
    )
    run.facts = Facts.of(found).model_dump(mode="json")
    if done.llm_error:
        log.warning("run %s: read without the LLM: %s", run.id, done.llm_error)
        message = "The second reader was not available, so only OCR read the pages."
        _add_problem(run, Problem(code="llm_unavailable", message=message, needs_officer=False))
    suggested = sum(line.suggested for line in lines)
    prompts = [vision.PROMPT_VERSION, *([items.PROMPT_VERSION] if suggested else [])]
    used = {
        "suggested_items": suggested,
        "input_tokens": sum(r.input_tokens for r in done.replies),
        "output_tokens": sum(r.output_tokens for r in done.replies),
        "llm_ms": max((r.latency_ms for r in done.replies), default=0),
        "cost_inr": str(done.cost_inr),
    }
    record(
        session,
        "claim.extracted",
        claim_id=run.claim_id,
        after={"run": run.number, "fields": len(found.values), "lines": len(lines)} | used,
        model_id=done.replies[0].model_id if done.replies else None,
        prompt_version=", ".join(prompts) if done.replies else None,
    )
    _next(session, POLICY, job)


def _best_of_each(values: Sequence[Value]) -> dict[str, Value]:
    best: dict[str, Value] = {}
    for value in values:
        rank = list(Confidence).index
        if value.name not in best or rank(value.confidence) < rank(best[value.name].confidence):
            best[value.name] = value
    return best


def as_text(value: Value) -> str:
    if isinstance(value.value, date | Decimal | str | int):
        return str(value.value)
    return value.text


# The policy


def _from_core(policy: CorePolicy) -> PolicyUsed:
    return PolicyUsed(
        source=PolicySource.CORE,
        plan=policies.plan_name(policy),
        member_name=policy.member_name,
        age=policy.age,
        birth_year=policy.date_of_birth.year,
        sum_insured=policy.sum_insured,
        first_start=policy.first_start,
    )


def _from_copy(row: PolicyRecord, problem: str | None = None) -> PolicyUsed:
    return PolicyUsed(
        source=PolicySource.OLD_COPY if problem else PolicySource.CORE,
        plan=row.plan,
        member_name=row.member_name,
        age=row.age,
        birth_year=row.date_of_birth.year,
        sum_insured=row.sum_insured,
        first_start=row.first_start_date,
        problem=problem,
    )


def _save_policy(session: Session, *, job: LeasedJob, used: PolicyUsed) -> None:
    run = _run(session, job)
    run.policy = used.model_dump(mode="json")
    after: dict[str, Any] = {"run": run.number, "source": used.source.value, "plan": used.plan}
    record(session, "policy.looked_up", claim_id=run.claim_id, after=after)
    _next(session, DECIDE, job)


def _save_policy_without_core(session: Session, *, job: LeasedJob, error: str) -> None:
    """An old copy of the record, or else what the ID card says. Never waits for the core."""
    run = _run(session, job)
    claim = session.get_one(Claim, run.claim_id)
    log.warning("run %s: the core gave no policy: %s", run.id, error)
    problem = f"The policy could not be checked in the core system ({error})."
    copy = session.get(PolicyRecord, claim.policy_number)
    if copy:
        used = _from_copy(copy, f"{problem} An older copy of its record was used.")
    else:
        rows = session.execute(
            select(ExtractedField.name, ExtractedField.value).where(
                ExtractedField.run_id == run.id, ExtractedField.chosen
            )
        )
        card = {name: value for name, value in rows if value}
        plans = {parse.squash(name): name for name in latest_ruleset().plans}
        insured = card.get("sum_insured")
        used = PolicyUsed(
            source=PolicySource.ID_CARD,
            plan=plans.get(parse.squash(card.get("plan", ""))),
            age=int(card["age"]) if card.get("age", "").isdigit() else None,
            sum_insured=Decimal(insured) if insured else None,
            problem=f"{problem} Plan and sum insured are from the ID card.",
        )
    _save_policy(session, job=job, used=used)
