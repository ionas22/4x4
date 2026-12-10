"""Mementouri pentru medicamentele persoanei vârstnice și istoricul aderenței.

Medicamentele aparțin unei persoane de tip „senior" (înregistrată cu PIN, fără cartelă). Doar ea
(intrată cu PIN-ul ei) și administratorul văd detaliile; pe ecranul comun apare numai un memento
generic („E ora medicamentelor pentru …"), fără numele medicamentelor.

Când sosește ora, bucla panoului creează doza („pending") și un eveniment de memento. Vârstnicul
confirmă din pagina lui („Am luat pastila"), cu până la `EARLY_CONFIRM_MIN` minute înainte de oră;
dacă doza nu e confirmată în `MISSED_AFTER_MIN` minute, devine „ratată".
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, Any

from edgeguard.store import SQLiteStore

if TYPE_CHECKING:  # pragma: no cover
    from edgeguard.home import HomeController

EARLY_CONFIRM_MIN = 30
MISSED_AFTER_MIN = 60
# Dozele unui medicament arhivat care nu mai sunt urmărite (nu intră în aderență)
SKIPPED = "skipped"
SENIOR_ROLE = "senior"


def to_utc_iso(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse_utc_iso(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


class MedicationService:
    def __init__(self, home: "HomeController", store: SQLiteStore) -> None:
        self.home = home
        self.store = store

    # ---------------------------------------------------------------- utilitare
    def _now(self) -> dt.datetime:
        return self.home.local_now()

    def _slot_dt(self, day: dt.date, hhmm: str) -> dt.datetime:
        h, m = (int(x) for x in hhmm.split(":"))
        return dt.datetime.combine(day, dt.time(h, m), tzinfo=self.home.tz())

    async def seniors(self) -> dict[int, str]:
        """Persoanele vârstnice înregistrate (id -> nume)."""
        return {p["id"]: p["name"] for p in await self.store.list_persons() if p["role"] == SENIOR_ROLE}

    async def active_meds(self, person_id: int | None = None) -> list[dict[str, Any]]:
        """Medicamentele urmărite: doar cele ale unei persoane vârstnice existente."""
        seniors = await self.seniors()
        if not seniors:
            return []
        if None in {m["person_id"] for m in await self.store.list_medications()}:
            # Medicamente adăugate înainte de legarea de persoană -> trec la primul vârstnic.
            await self.store.claim_orphan_medications(min(seniors))
        meds = await self.store.list_medications(person_id=person_id)
        return [m for m in meds if m["person_id"] in seniors]

    def _today_slots(self, meds: list[dict[str, Any]], now: dt.datetime) -> list[tuple[dict[str, Any], str, dt.datetime]]:
        """Orele de azi ale fiecărui medicament, de la momentul adăugării lui încolo."""
        out: list[tuple[dict[str, Any], str, dt.datetime]] = []
        for med in meds:
            created = parse_utc_iso(med["created_at"]).astimezone(self.home.tz())
            for t in med["times"]:
                slot = self._slot_dt(now.date(), t)
                # Un medicament adăugat azi la 14:00 nu are doză „ratată" la 08:00.
                if slot + dt.timedelta(minutes=EARLY_CONFIRM_MIN) < created:
                    continue
                out.append((med, t, slot))
        out.sort(key=lambda x: (x[2], x[0]["name"].lower()))
        return out

    async def _event(self, rule: str, severity: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
        return await self.store.insert_event(
            rule=rule, severity=severity, message=message, acknowledged=severity == "info", details=details
        )

    # ------------------------------------------------------------- bucla panoului
    async def tick(self) -> list[dict[str, Any]]:
        """Creează dozele ajunse la scadență și marchează ca ratate pe cele neconfirmate.

        Evenimentele (vizibile tuturor în Alerte) nu conțin numele medicamentelor."""
        now = self._now()
        fired: list[dict[str, Any]] = []
        seniors = await self.seniors()
        meds = await self.active_meds()
        due_by_person: dict[int, int] = {}
        for med, t, slot in self._today_slots(meds, now):
            if slot > now:
                continue
            if await self.store.ensure_dose(med["id"], now.date().isoformat(), t, to_utc_iso(slot)):
                due_by_person[med["person_id"]] = due_by_person.get(med["person_id"], 0) + 1
        for pid, count in due_by_person.items():
            fired.append(
                await self._event(
                    "medication_due",
                    "info",
                    f"E ora medicamentelor pentru {seniors.get(pid, 'vârstnic')} "
                    f"({count} {'doză' if count == 1 else 'doze'}) · intră cu PIN-ul pentru detalii",
                    {"person_id": pid, "count": count},
                )
            )

        limit = now.astimezone(dt.timezone.utc) - dt.timedelta(minutes=MISSED_AFTER_MIN)
        active_ids = {m["id"] for m in meds}
        for dose in await self.store.list_pending_doses():
            if dose["med_id"] not in active_ids:
                await self.store.set_dose_status(dose["id"], SKIPPED)
                continue
            if parse_utc_iso(dose["due_at"]) <= limit:
                await self.store.set_dose_status(dose["id"], "missed")
                fired.append(
                    await self._event(
                        "medication_missed",
                        "warning",
                        f"Doză neconfirmată de la {dose['slot_time']} ({seniors.get(dose['person_id'], 'vârstnic')})",
                        {"person_id": dose["person_id"], "dose_id": dose["id"], "slot": dose["slot_time"]},
                    )
                )
        return fired

    # --------------------------------------------------------------- confirmare
    async def confirmable_doses(self, person_id: int | None = None) -> list[dict[str, Any]]:
        """Dozele care pot fi confirmate acum: scadente (pending) sau care urmează în fereastra de 30 min."""
        now = self._now()
        today = now.date().isoformat()
        result: list[dict[str, Any]] = []
        for med, t, slot in self._today_slots(await self.active_meds(person_id), now):
            if slot - dt.timedelta(minutes=EARLY_CONFIRM_MIN) > now:
                continue
            await self.store.ensure_dose(med["id"], today, t, to_utc_iso(slot))
            dose = await self.store.find_dose(med["id"], today, t)
            if dose and dose["status"] == "pending":
                result.append(dose)
        return result

    async def confirm_dose(self, dose_id: int, by: str) -> dict[str, Any] | None:
        dose = await self.store.get_dose(dose_id)
        if dose is None:
            return None
        if dose["status"] == "taken":
            return dose
        await self.confirm_doses([dose], by=by, via="panel")
        return await self.store.get_dose(dose_id)

    async def confirm_doses(self, doses: list[dict[str, Any]], by: str, via: str) -> list[dict[str, Any]]:
        if not doses:
            return []
        now_iso = to_utc_iso(dt.datetime.now(dt.timezone.utc))
        for d in doses:
            await self.store.set_dose_status(d["id"], "taken", taken_at=now_iso, by=by, via=via)
        await self._event(
            "medication_taken",
            "info",
            f"Medicamente confirmate de {by} ({len(doses)} {'doză' if len(doses) == 1 else 'doze'})",
            {"dose_ids": [d["id"] for d in doses], "via": via, "by": by},
        )
        return doses

    # -------------------------------------------------------------- vizualizare
    async def today_view(self, person_id: int | None = None) -> dict[str, Any]:
        now = self._now()
        today = now.date().isoformat()
        seniors = await self.seniors()
        meds = await self.active_meds(person_id)
        doses = {(d["med_id"], d["slot_time"]): d for d in await self.store.list_doses(today, today)}
        items: list[dict[str, Any]] = []
        for med, t, slot in self._today_slots(meds, now):
            dose = doses.get((med["id"], t))
            status = dose["status"] if dose else "upcoming"
            if status == SKIPPED:
                continue
            can_confirm = status == "pending" or (
                status == "upcoming" and slot - dt.timedelta(minutes=EARLY_CONFIRM_MIN) <= now
            )
            items.append(
                {
                    "med_id": med["id"],
                    "person_id": med["person_id"],
                    "person_name": seniors.get(med["person_id"]),
                    "name": med["name"],
                    "dose": med["dose"],
                    "notes": med["notes"],
                    "time": t,
                    "due_at": to_utc_iso(slot),
                    "status": status,
                    "dose_id": dose["id"] if dose else None,
                    "taken_at": dose["taken_at"] if dose else None,
                    "confirmed_by": dose["confirmed_by"] if dose else None,
                    "can_confirm": can_confirm,
                }
            )
        nxt = next((i for i in items if i["status"] in ("pending", "upcoming")), None)
        return {
            "date": today,
            "items": items,
            "next": nxt,
            "taken": sum(1 for i in items if i["status"] == "taken"),
            "missed": sum(1 for i in items if i["status"] == "missed"),
            "total": len(items),
            "meds_count": len(meds),
            "seniors": [{"id": k, "name": v} for k, v in seniors.items()],
            "early_confirm_min": EARLY_CONFIRM_MIN,
            "missed_after_min": MISSED_AFTER_MIN,
        }

    async def alert_view(self) -> dict[str, Any]:
        """Memento pentru ecranul comun: doar câte doze sunt de luat acum și pentru cine (fără detalii)."""
        view = await self.today_view()
        due = [i for i in view["items"] if i["status"] == "pending"]
        names = sorted({i["person_name"] for i in due if i["person_name"]})
        return {"due_now": len(due), "persons": names}

    async def history(self, days: int, person_id: int | None = None) -> dict[str, Any]:
        today = self._now().date()
        start = today - dt.timedelta(days=days - 1)
        doses = [
            d
            for d in await self.store.list_doses(start.isoformat(), today.isoformat())
            if d["status"] != SKIPPED and (person_id is None or d["person_id"] == person_id)
        ]
        by_day: dict[str, dict[str, int]] = {}
        for i in range(days):
            key = (start + dt.timedelta(days=i)).isoformat()
            by_day[key] = {"taken": 0, "missed": 0, "pending": 0}
        per_med: dict[int, dict[str, Any]] = {}
        for d in doses:
            by_day.setdefault(d["slot_date"], {"taken": 0, "missed": 0, "pending": 0})[d["status"]] += 1
            m = per_med.setdefault(d["med_id"], {"med_id": d["med_id"], "name": d["med_name"], "taken": 0, "missed": 0, "pending": 0})
            m[d["status"]] += 1

        def pct(taken: int, missed: int) -> int | None:
            return round(100 * taken / (taken + missed)) if taken + missed else None

        taken = sum(1 for d in doses if d["status"] == "taken")
        missed = sum(1 for d in doses if d["status"] == "missed")
        return {
            "days": days,
            "adherence_pct": pct(taken, missed),
            "taken": taken,
            "missed": missed,
            "daily": [{"date": k, **v, "adherence_pct": pct(v["taken"], v["missed"])} for k, v in sorted(by_day.items())],
            "per_med": [{**m, "adherence_pct": pct(m["taken"], m["missed"])} for m in per_med.values()],
            "recent": [d for d in reversed(doses) if d["status"] != "pending"][:40],
        }
