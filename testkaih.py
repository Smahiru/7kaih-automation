#!/usr/bin/env python3
"""Automated daily journal submission client for 7KAIH (SMKN 1 Wonosobo)."""

from __future__ import annotations

import json
import logging
import os
import random
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

BASE_URL = "https://hebat.smkn1wonosobo.sch.id"
WIB = ZoneInfo("Asia/Jakarta")
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "data_jurnal.json"
REQUEST_TIMEOUT = 30

MONTHS_ID = {
    1: "Januari",
    2: "Februari",
    3: "Maret",
    4: "April",
    5: "Mei",
    6: "Juni",
    7: "Juli",
    8: "Agustus",
    9: "September",
    10: "Oktober",
    11: "November",
    12: "Desember",
}

MONTHS_ID_SHORT = {
    1: "Jan",
    2: "Feb",
    3: "Mar",
    4: "Apr",
    5: "Mei",
    6: "Jun",
    7: "Jul",
    8: "Agu",
    9: "Sep",
    10: "Okt",
    11: "Nov",
    12: "Des",
}

WEEKDAYS_ID = {
    0: "senin",
    1: "selasa",
    2: "rabu",
    3: "kamis",
    4: "jumat",
    5: "sabtu",
    6: "minggu",
}


class WIBFormatter(logging.Formatter):
    """Formats log timestamps consistently in Asia/Jakarta (WIB)."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=WIB)
        return dt.strftime(datefmt or "%Y-%m-%d %H:%M:%S WIB")


def configure_logging() -> logging.Logger:
    logger = logging.getLogger("kaih")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(WIBFormatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
    return logger


log = configure_logging()


@dataclass(frozen=True)
class JournalModule:
    """Declarative definition of a single 7KAIH journal module."""

    name: str
    form_route: str
    data_route: str
    submit_endpoint: str
    build_payload: Callable[[str], dict[str, str]]


@dataclass(frozen=True)
class ModuleResult:
    """Execution outcome for a single journal module."""

    name: str
    status: str
    detail: str
    http_status: int | None = None


class ScheduleResolver:
    """Resolves daily schedule rules, seeded activity selection, and time jitter."""

    def __init__(self, config: dict[str, Any], today: date) -> None:
        self.config = config
        self.settings: dict[str, Any] = config.get("pengaturan", {})
        self.today = today
        self.iso_date = today.strftime("%Y-%m-%d")
        self.indonesian_date = f"{today.day} {MONTHS_ID[today.month]} {today.year}"
        self.is_long_holiday = self._check_long_holiday()
        self.is_school_day = (today.weekday() <= 4) and not self.is_long_holiday

    @property
    def day_mode(self) -> str:
        if self.is_long_holiday:
            return "long_holiday"
        return "school" if self.is_school_day else "weekend"

    def _check_long_holiday(self) -> bool:
        start_raw = str(self.settings.get("libur_panjang_mulai", "")).strip()
        end_raw = str(self.settings.get("libur_panjang_selesai", "")).strip()
        if not start_raw or not end_raw:
            return False
        try:
            start_date = datetime.strptime(start_raw, "%Y-%m-%d").date()
            end_date = datetime.strptime(end_raw, "%Y-%m-%d").date()
            return start_date <= self.today <= end_date
        except ValueError:
            log.warning(
                "Invalid holiday date range in configuration | start=%s end=%s",
                start_raw,
                end_raw,
            )
            return False

    def date_variants(self) -> tuple[str, ...]:
        month_full = MONTHS_ID[self.today.month]
        month_short = MONTHS_ID_SHORT[self.today.month]
        return (
            self.iso_date,
            self.today.strftime("%d/%m/%Y"),
            self.today.strftime("%d-%m-%Y"),
            f"{self.today.day} {month_full} {self.today.year}",
            f"{self.today.day:02d} {month_full} {self.today.year}",
            f"{self.today.day} {month_short} {self.today.year}",
            f"{self.today.day:02d} {month_short} {self.today.year}",
        )

    def is_recorded(self, html: str) -> bool:
        """Checks whether today's date appears in table content outside form inputs."""
        stripped = re.sub(r"<input\b[^>]*>", "", html, flags=re.IGNORECASE).lower()
        return any(variant.lower() in stripped for variant in self.date_variants())

    def jitter_time(
        self,
        start_key: str,
        end_key: str,
        legacy_key: str,
        default_time: str,
        salt: str,
    ) -> str:
        """Returns a deterministic daily HH:MM value within [start, end]."""
        fallback = (
            str(self.settings.get(legacy_key, default_time)).strip() or default_time
        )
        start_raw = str(self.settings.get(start_key, "")).strip()
        end_raw = str(self.settings.get(end_key, "")).strip()
        if not start_raw or not end_raw:
            return fallback

        try:
            h1, m1 = map(int, start_raw.split(":"))
            h2, m2 = map(int, end_raw.split(":"))
            start_min = h1 * 60 + m1
            end_min = h2 * 60 + m2
            span = (end_min - start_min) % 1440
            rng = random.Random(f"{self.iso_date}:{salt}")
            chosen = (start_min + rng.randint(0, span)) % 1440
            return f"{chosen // 60:02d}:{chosen % 60:02d}"
        except ValueError:
            log.warning(
                "Invalid time window in configuration | start=%s end=%s fallback=%s",
                start_raw,
                end_raw,
                fallback,
            )
            return fallback

    def select_item(self, items: list[dict[str, Any]], salt: str) -> dict[str, Any]:
        """Selects an item matching weekday or school/holiday filters using a daily seed."""
        if not items:
            raise ValueError(f"Empty item pool for category '{salt}'")

        weekday_name = WEEKDAYS_ID[self.today.weekday()]

        def normalize_tag(raw: Any) -> str:
            return str(raw or "").strip().lower().replace("'", "")

        pool: list[dict[str, Any]] = []
        if not self.is_long_holiday:
            pool = [i for i in items if normalize_tag(i.get("hari")) == weekday_name]

        if not pool:
            pool = [
                i
                for i in items
                if normalize_tag(i.get("hari")) in ("", "semua")
                or (normalize_tag(i.get("hari")) == "sekolah" and self.is_school_day)
                or (normalize_tag(i.get("hari")) == "libur" and not self.is_school_day)
            ]

        if not pool:
            pool = items

        rng = random.Random(f"{self.iso_date}:{salt}")
        return rng.choice(pool)

    def resolve_study_pool(self) -> tuple[str, list[dict[str, Any]]]:
        """Resolves the active study preset with fallback to legacy daftar_materi."""
        presets = self.config.get("preset_materi")
        if isinstance(presets, dict) and presets:
            active = str(self.config.get("jurusan_aktif", "umum")).strip().lower()
            if active in presets and presets[active]:
                return active, presets[active]
            fallback_key = "umum" if "umum" in presets else next(iter(presets.keys()))
            log.warning(
                "Unknown study preset '%s'; falling back to '%s'",
                active,
                fallback_key,
            )
            return fallback_key, presets[fallback_key]

        legacy_items = self.config.get("daftar_materi", [])
        return "legacy", legacy_items


class KaihClient:
    """HTTP client encapsulating session authentication and journal submissions."""

    def __init__(
        self,
        base_url: str,
        resolver: ScheduleResolver,
        student_id: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.resolver = resolver
        self.student_id = student_id
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Origin": self.base_url,
                "Referer": f"{self.base_url}/dashboard",
            }
        )

    def login(self, username: str, password: str) -> bool:
        try:
            resp = self.session.post(
                f"{self.base_url}/cek_login",
                data={"username": username, "password": password},
                allow_redirects=True,
                timeout=REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            log.error("Authentication request failed | error=%s", exc)
            return False

        if "logout" in resp.text.lower() or "dashboard" in resp.url.lower():
            log.info("Session authenticated | http=%d", resp.status_code)
            return True

        log.error(
            "Authentication rejected | http=%d url=%s", resp.status_code, resp.url
        )
        return False

    @staticmethod
    def _extract_student_id(html: str) -> str | None:
        patterns = (
            r'name=["\']id_siswa["\'][^>]*value=["\']([^"\']+)["\']',
            r'value=["\']([^"\']+)["\'][^>]*name=["\']id_siswa["\']',
        )
        for pattern in patterns:
            match = re.search(pattern, html, re.IGNORECASE)
            if match and match.group(1).strip():
                return match.group(1).strip()
        return None

    def _resolve_student_id(self, form_route: str) -> str | None:
        if self.student_id:
            return self.student_id
        resp = self.session.get(
            f"{self.base_url}/{form_route}", timeout=REQUEST_TIMEOUT
        )
        if resp.status_code == 200 and "login" not in resp.url.lower():
            self.student_id = self._extract_student_id(resp.text)
            if self.student_id:
                log.info("Student ID resolved from form | source=/%s", form_route)
        return self.student_id

    def process_module(self, module: JournalModule) -> ModuleResult:
        try:
            data_resp = self.session.get(
                f"{self.base_url}/{module.data_route}",
                timeout=REQUEST_TIMEOUT,
            )
            if data_resp.status_code != 200 or "login" in data_resp.url.lower():
                log.error(
                    "Module=%s status=failed reason=unreachable_data_route http=%d",
                    module.name,
                    data_resp.status_code,
                )
                return ModuleResult(
                    module.name,
                    "failed",
                    "unreachable_data_route",
                    data_resp.status_code,
                )

            if self.resolver.is_recorded(data_resp.text):
                log.info(
                    "Module=%s status=skipped reason=already_recorded", module.name
                )
                return ModuleResult(module.name, "skipped", "already_recorded", 200)

            sid = self._resolve_student_id(module.form_route)
            if not sid:
                log.error(
                    "Module=%s status=failed reason=missing_student_id", module.name
                )
                return ModuleResult(module.name, "failed", "missing_student_id")

            payload = module.build_payload(sid)
            post_resp = self.session.post(
                f"{self.base_url}/{module.submit_endpoint}",
                data=payload,
                allow_redirects=True,
                timeout=REQUEST_TIMEOUT,
            )

            if post_resp.status_code != 200 or "login" in post_resp.url.lower():
                log.error(
                    "Module=%s status=failed endpoint=%s http=%d",
                    module.name,
                    module.submit_endpoint,
                    post_resp.status_code,
                )
                return ModuleResult(
                    module.name, "failed", "submit_rejected", post_resp.status_code
                )

            verified = self.resolver.is_recorded(post_resp.text)
            if not verified:
                verify_resp = self.session.get(
                    f"{self.base_url}/{module.data_route}",
                    timeout=REQUEST_TIMEOUT,
                )
                verified = verify_resp.status_code == 200 and self.resolver.is_recorded(
                    verify_resp.text
                )

            if verified:
                log.info(
                    "Module=%s status=submitted endpoint=%s http=%d verified=true",
                    module.name,
                    module.submit_endpoint,
                    post_resp.status_code,
                )
                return ModuleResult(
                    module.name, "submitted", "verified", post_resp.status_code
                )

            log.warning(
                "Module=%s status=submitted endpoint=%s http=%d verified=false",
                module.name,
                module.submit_endpoint,
                post_resp.status_code,
            )
            return ModuleResult(
                module.name, "submitted", "unverified_table", post_resp.status_code
            )

        except requests.RequestException as exc:
            log.error(
                "Module=%s status=failed reason=network_error error=%s",
                module.name,
                exc,
            )
            return ModuleResult(module.name, "failed", "network_error")


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def build_modules(
    config: dict[str, Any],
    resolver: ScheduleResolver,
    wake_time: str,
    sleep_time: str,
    study_items: list[dict[str, Any]],
) -> list[JournalModule]:
    iso = resolver.iso_date
    settings = resolver.settings
    worship = config.get("ibadah", {})

    sport = resolver.select_item(config.get("daftar_olahraga", []), "olahraga")
    meal = resolver.select_item(config.get("daftar_makan", []), "makan")
    study = resolver.select_item(study_items, "belajar")
    social = resolver.select_item(
        config.get("daftar_bermasyarakat", []), "bermasyarakat"
    )

    worship_mode = str(worship.get("mode", "islam")).strip().lower()
    if worship_mode == "non":
        non_islam = worship.get("non_islam", {})
        worship_module = JournalModule(
            name="ibadah",
            form_route="ibadah",
            data_route="ibadah-non-data",
            submit_endpoint="ibadah-non-tambah",
            build_payload=lambda sid: {
                "tanggal": iso,
                "id_siswa": sid,
                "kegiatan": str(non_islam.get("kegiatan", "Berdoa")),
                "deskripsi": str(
                    non_islam.get("deskripsi", "Melaksanakan ibadah harian")
                ),
            },
        )
    else:
        worship_module = JournalModule(
            name="ibadah",
            form_route="ibadah",
            data_route="ibadah-islam-data",
            submit_endpoint="ibadah-islam-tambah",
            build_payload=lambda sid: {
                "tanggal": iso,
                "id_siswa": sid,
                "subuh": str(worship.get("subuh", "Ya")),
                "dzuhur": str(worship.get("dzuhur", "Ya")),
                "ashar": str(worship.get("ashar", "Ya")),
                "maghrib": str(worship.get("maghrib", "Ya")),
                "isya": str(worship.get("isya", "Ya")),
                "keterangan": str(worship.get("keterangan", "-")),
            },
        )

    return [
        JournalModule(
            name="bangun-pagi",
            form_route="bangun-pagi",
            data_route="bangun-pagi-data",
            submit_endpoint="bangun-pagi-tambah",
            build_payload=lambda sid: {
                "tanggal": iso,
                "id_siswa": sid,
                "bangun_pukul": wake_time,
                "aktivitas": str(settings.get("aktivitas_bangun", "shalat subuh")),
            },
        ),
        worship_module,
        JournalModule(
            name="olahraga",
            form_route="olahraga",
            data_route="olahraga-data",
            submit_endpoint="olahraga-tambah",
            build_payload=lambda sid: {
                "tanggal": iso,
                "id_siswa": sid,
                "nama": str(sport["nama"]),
                "mulai": str(sport["mulai"]),
                "berakhir": str(sport["berakhir"]),
            },
        ),
        JournalModule(
            name="makan-sehat",
            form_route="makan-sehat",
            data_route="makan-sehat-data",
            submit_endpoint="makan-sehat-tambah",
            build_payload=lambda sid: {
                "tanggal": iso,
                "id_siswa": sid,
                "pagi": str(meal["pagi"]),
                "siang": str(meal["siang"]),
                "sore": str(meal["sore"]),
            },
        ),
        JournalModule(
            name="belajar",
            form_route="belajar",
            data_route="belajar-data",
            submit_endpoint="belajar-tambah",
            build_payload=lambda sid: {
                "tanggal": iso,
                "id_siswa": sid,
                "kegiatan": str(study["kegiatan"]),
                "hasil": str(study["hasil"]),
            },
        ),
        JournalModule(
            name="bermasyarakat",
            form_route="bermasyarakat",
            data_route="bermasyarakat-data",
            submit_endpoint="bermasyarakat-tambah",
            build_payload=lambda sid: {
                "tanggal": iso,
                "id_siswa": sid,
                "kegiatan": str(social["kegiatan"]),
                "perasaan": str(social["perasaan"]),
            },
        ),
        JournalModule(
            name="tidur-cepat",
            form_route="tidur-cepat",
            data_route="tidur-cepat-data",
            submit_endpoint="tidur-cepat-tambah",
            build_payload=lambda sid: {
                "tanggal": iso,
                "id_siswa": sid,
                "waktu": sleep_time,
            },
        ),
    ]


def write_step_summary(
    results: list[ModuleResult],
    resolver: ScheduleResolver,
    duration_s: float,
) -> None:
    """Writes a Markdown execution table when running inside GitHub Actions."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return

    lines = [
        f"### 7KAIH Execution Summary ({resolver.indonesian_date})",
        "",
        "| Module | Status | Detail | HTTP |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for item in results:
        http_col = str(item.http_status) if item.http_status is not None else "-"
        lines.append(
            f"| `{item.name}` | `{item.status}` | `{item.detail}` | {http_col} |"
        )
    lines.extend(
        ["", f"Completed in `{duration_s:.2f}s` (`mode={resolver.day_mode}`).", ""]
    )

    try:
        with Path(summary_path).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
    except OSError as exc:
        log.warning("Unable to write GITHUB_STEP_SUMMARY | error=%s", exc)


def main() -> int:
    started_at = time.monotonic()

    username = os.environ.get("USERNAME_KAIH", "").strip()
    password = os.environ.get("PASSWORD_KAIH", "").strip()
    env_student_id = os.environ.get("ID_KAIH", "").strip() or None

    if not username or not password:
        log.error(
            "Missing required credentials: USERNAME_KAIH and PASSWORD_KAIH must be set"
        )
        return 1

    try:
        config = load_config()
        today = datetime.now(WIB).date()
        resolver = ScheduleResolver(config, today)
        wake_time = resolver.jitter_time(
            "bangun_mulai", "bangun_selesai", "bangun_pukul", "05:00", "bangun"
        )
        sleep_time = resolver.jitter_time(
            "tidur_mulai", "tidur_selesai", "jam_tidur", "22:00", "tidur"
        )
        preset_name, study_items = resolver.resolve_study_pool()
        modules = build_modules(config, resolver, wake_time, sleep_time, study_items)
    except (FileNotFoundError, json.JSONDecodeError, KeyError, ValueError) as exc:
        log.error("Configuration error | error=%s", exc)
        return 1

    log.info(
        "Context initialized | date=%s mode=%s preset=%s wake=%s sleep=%s",
        resolver.iso_date,
        resolver.day_mode,
        preset_name,
        wake_time,
        sleep_time,
    )

    client = KaihClient(BASE_URL, resolver, student_id=env_student_id)
    if not client.login(username, password):
        return 1

    results = [client.process_module(module) for module in modules]
    duration_s = time.monotonic() - started_at

    submitted = sum(1 for r in results if r.status == "submitted")
    skipped = sum(1 for r in results if r.status == "skipped")
    failed = sum(1 for r in results if r.status == "failed")

    log.info(
        "Run completed | submitted=%d skipped=%d failed=%d duration=%.2fs",
        submitted,
        skipped,
        failed,
        duration_s,
    )
    write_step_summary(results, resolver, duration_s)

    return 1 if failed > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
