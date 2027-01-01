"""Opens the chosen browser. Any other protocol needs the student's approval first."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from .audit import AuditLog
from .confirm import Confirmer
from .drivers.base import Driver, DriverError
from .drivers.negotiate import Choice, available, create
from .gate import PolicyGate


async def open_driver(key: str, portal_url: str, downloads: Path, confirmer: Confirmer, note: Callable[[str], None], headless: bool = False, choices: list[Choice] | None = None, log: AuditLog | None = None) -> Driver:
    choices = available() if choices is None else choices
    current = next((c for c in choices if c.key == key), None)
    if current is None:
        raise DriverError("that browser was not found on this computer")
    rest = [c for c in choices if c.key != key]
    while True:
        driver = create(current, downloads, headless)
        try:
            await driver.attach(portal_url)
            note(driver.label())
            return driver
        except (DriverError, OSError) as e:
            await driver.close()
            why = str(e).rstrip(".")
        note(f"driver={current.protocol} failed: {why}")
        if not rest:
            raise DriverError(why)
        new = rest.pop(0)
        approved = await PolicyGate.approve_switch(confirmer, current, new, why)
        if log:
            log.write(
                "protocol-switch", "READ_ONLY", "switched" if approved else "refused", policy_decision="confirm", reasons=[why],
                confirmation_status="approved" if approved else "denied", old=current.protocol, new=new.protocol,
            )
        if not approved:
            raise DriverError(f"{current.label} could not be used ({why}), and no other browser was approved")
        current = new
