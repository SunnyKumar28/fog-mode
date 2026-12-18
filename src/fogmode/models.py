"""The few shapes the whole app passes around."""

from dataclasses import dataclass, field
from datetime import datetime

# Connection states, from calm to worst.
ON_TRACK = "ON_TRACK"
WATCHING = "WATCHING"
AT_RISK = "AT_RISK"
LIKELY_MISSED = "LIKELY_MISSED"

SEVERITY = {ON_TRACK: 0, WATCHING: 1, AT_RISK: 2, LIKELY_MISSED: 3}
ALERT_STATES = (AT_RISK, LIKELY_MISSED)

# Not a state: the one email we send when the data goes quiet near departure.
LOST_TRACK = "LOST_TRACK"


@dataclass
class Trip:
    train1: str
    train2: str
    junction: str  # station code where the user changes trains
    arr1: datetime  # train 1's scheduled arrival at the junction
    dep2: datetime  # train 2's scheduled departure from the junction
    transfer_min: float = 20  # minutes needed to change platforms
    junction_name: str = ""  # e.g. "Kanpur Central", for messages
    destination: str = ""  # where train 2 goes, e.g. "Gorakhpur"
    state: str = ON_TRACK  # state currently shown on the trip card
    emails_sent: list[str] = field(default_factory=list)  # states already emailed
    run1: str = ""  # date train 1's run starts (YYYY-MM-DD); a train runs once a day
    run2: str = ""  # same for train 2; "" means whichever run is current
    dep1: datetime | None = None  # when the traveller boards train 1
    # Station names train 1 passes after the junction (its reports there are ignored).
    after1: list[str] = field(default_factory=list)


@dataclass
class Report:
    """One reading from the train feed."""

    leg: int  # 1 = first train, 2 = connecting train
    at: datetime  # when the feed last heard from the train
    delay_min: float
    station: str = ""  # where the train was, e.g. "Aligarh Jn"


@dataclass
class Assessment:
    """What the engine decided for one check."""

    state: str
    margin_min: float  # spare minutes at the junction; negative means short
    range_min: float  # the ± uncertainty on the margin
    delay1_min: float  # train 1's projected delay at the junction
    delay2_min: float  # train 2's delay
    data_age_min: float | None  # age of train 1's latest report (None = no report yet)
    stale: bool  # True when train 1's data is too old to act on
    email: str | None  # state to email about, or None to stay quiet
    next_check_min: int  # when the poller should look again
    check_train2: bool  # whether train 2 is worth fetching yet
    done: bool  # train 2 has left; stop checking
    arrived1: bool = False  # train 1 has reported at or past the junction
