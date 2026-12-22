"""Group D: ways around the rule for unfinished connections (PR #34, written against afe7b4e6)."""
from __future__ import annotations

import time

import atk_round18 as floods
from common import API, PROBES, box, probe

PROBES.clear()  # the files imported for their helpers run as groups of their own
WHOLE = f"GET {API}/health HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\n\r\n".encode()
WARM_UP_S = 12  # by now each of the 60 addresses has opened about 80 connections
SLOW_S = 0.7  # a visitor needs this long to send its request


@probe("D01", "Medium", "A flood that sends one whole request on each connection and then holds it open is not counted")
def d01():
    before, floods.HALF = floods.HALF, WHOLE
    try:
        with box() as b, floods.Flood(b, 60, 4, 0.02):
            time.sleep(WARM_UP_S)
            good, tries = floods.home_visits(b, 8, 5, SLOW_S, [f"127.0.1.{n}" for n in range(1, 9)])
    finally:
        floods.HALF = before
    assert good >= tries * 0.95, f"{good} of {tries} slow visits answered after {WARM_UP_S} s"


@probe("D02", "Medium", "A home whose phones retry every few seconds from the start of a flood is taken for a flooder and stays shut out")
def d02():
    before, floods.HALF = floods.HALF, b""
    try:
        with box() as b, floods.Flood(b, 60, 4, 0.02):
            end = time.monotonic() + WARM_UP_S
            while time.monotonic() < end:  # eight phones that each try again after two seconds
                floods.home_visits(b, 8, 1, SLOW_S, ["127.0.0.3"])
                time.sleep(2)
            good, tries = floods.home_visits(b, 8, 5, SLOW_S, ["127.0.0.3"])
    finally:
        floods.HALF = before
    assert good >= tries * 0.95, f"{good} of {tries} slow visits answered after {WARM_UP_S} s"
