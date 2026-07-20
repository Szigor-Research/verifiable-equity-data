from __future__ import annotations

from datetime import UTC, datetime

NOW = datetime(2026, 7, 16, 10, tzinfo=UTC)
NASDAQ_PRIMARY = (
    b"Symbol|Security Name|Market Category|Test Issue|Financial Status|"
    b"Round Lot Size|ETF|NextShares\n"
    b"ALFA|Alpha Inc Common Stock|Q|N|N|100|N|N\n"
    b"FUND|Example Exchange Traded Fund|G|N|N|100|Y|N\n"
    b"TEST|Test Security|Q|Y|N|100|N|N\n"
    b"File Creation Time: 0716202610:00|||||||\n"
)
NASDAQ_OTHER = (
    b"ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|"
    b"Test Issue|NASDAQ Symbol\n"
    b"BETA|Beta Inc Common Stock|N|BETA|N|100|N|BETA\n"
    b"File Creation Time: 0716202610:00|||||||\n"
)
SEC_CROSSWALK = (
    b'{"fields":["cik","name","ticker","exchange"],"data":['
    b'[10,"Alpha Inc","ALFA","Nasdaq"],[20,"Beta Inc","BETA","NYSE"]]}'
)
