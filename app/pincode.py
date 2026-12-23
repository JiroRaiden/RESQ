"""Four separate answers about a pincode. None of them is guessed from another."""

import re
from dataclasses import dataclass
from enum import StrEnum

from app.tms_client import TMSClient, TMSError

# Three-digit prefixes of the ten pilot cities. In the 2,000 supplied NDRs every
# pincode of a city has its prefix. Other prefixes are reported as not recognised.
PILOT_PREFIXES = {"110": "Delhi", "226": "Lucknow", "302": "Jaipur", "400": "Mumbai", "411": "Pune",
                  "500": "Hyderabad", "560": "Bengaluru", "600": "Chennai", "641": "Coimbatore",
                  "800": "Patna"}


class Answer(StrEnum):
    YES = "YES"
    NO = "NO"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class PincodeCheck:
    pincode: str
    valid_format: bool
    city: str | None        # None: not recognised, which does not mean wrong
    serviceable: Answer     # only the TMS can say YES or NO
    cod_eligible: Answer    # no source provides this, so it stays UNKNOWN

    @property
    def usable(self) -> bool:
        return self.valid_format and self.serviceable is Answer.YES


def valid_format(pincode: str) -> bool:
    return re.fullmatch(r"[1-9][0-9]{5}", pincode) is not None


async def check_pincode(client: TMSClient, pincode: str) -> PincodeCheck:
    if not valid_format(pincode):
        return PincodeCheck(pincode, False, None, Answer.NO, Answer.UNKNOWN)
    try:
        body = await client.get_pincode(pincode)
    except TMSError:
        body = {}
    if body.get("pincode") != pincode or not isinstance(body.get("serviceable"), bool):
        serviceable = Answer.UNKNOWN
    else:
        serviceable = Answer.YES if body["serviceable"] and body.get("valid") is not False else Answer.NO
    return PincodeCheck(pincode, True, PILOT_PREFIXES.get(pincode[:3]), serviceable, Answer.UNKNOWN)
