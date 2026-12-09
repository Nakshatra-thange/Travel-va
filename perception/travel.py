"""Small evaluation vocabulary. Alias coverage is editorial and nonexhaustive."""

from dataclasses import dataclass

RAIL = "https://www.indianrail.gov.in/mail_express_trn_list.html"
DELHI = "https://www.newdelhiairport.in/factsheet/"
BLR = "https://www.iata.org/PublicationDetails/Search/Search?airport.search=BLR&currentBlock=314384&currentPage=12572"


@dataclass(frozen=True, slots=True)
class TravelTerm:
    id: str
    name: str
    aliases: tuple[str, ...]
    source: str

    @property
    def code(self):
        return self.id.split(":", 1)[1] if self.id.startswith(("rail:", "iata:")) else None


TERMS = (
    TravelTerm("rail:CSMT", "Chhatrapati Shivaji Maharaj Terminus",
               ("छत्रपति शिवाजी महाराज टर्मिनस", "Shivaji Terminus", "Chhatrapati Shivaji Maharaj T"), RAIL),
    TravelTerm("rail:NZM", "Hazrat Nizamuddin",
               ("हज़रत निज़ामुद्दीन", "हजरत निजामुद्दीन", "Nizamuddin", "Hazrat Nizamudeen"), RAIL),
    TravelTerm("rail:SBC", "KSR Bengaluru",
               ("के एस आर बेंगलुरु", "KSR Bangalore", "Krantivira Sangolli Rayanna Bengaluru"), RAIL),
    TravelTerm("rail:LTT", "Lokmanya Tilak Terminus",
               ("लोकमान्य तिलक टर्मिनस", "Lokmanya Tilak Terminal"), RAIL),
    TravelTerm("rail:ADI", "Ahmedabad Junction",
               ("अहमदाबाद जंक्शन", "Ahmedabad Jn", "Ahmadabad Junction"), RAIL),
    TravelTerm("iata:DEL", "Indira Gandhi International Airport",
               ("इंदिरा गांधी अंतरराष्ट्रीय हवाई अड्डा", "IGI Airport", "Delhi Airport"), DELHI),
    TravelTerm("iata:BLR", "Kempegowda International Airport",
               ("केम्पेगौड़ा अंतरराष्ट्रीय हवाई अड्डा", "Bengaluru Airport", "Bangalore Airport"), BLR),
    TravelTerm("city:bengaluru", "Bengaluru", ("बेंगलुरु", "Bangalore"), BLR),
    TravelTerm("city:mumbai", "Mumbai", ("मुंबई", "Bombay"), RAIL),
    TravelTerm("city:delhi", "Delhi", ("दिल्ली", "Dilli", "New Delhi"), DELHI),
)
TRAVEL_WORDS = ("PNR", "Tatkal", "तत्काल", "waitlist", "waiting list", "platform", "boarding pass", "layover")
BY_ID = {entry.id: entry for entry in TERMS}


def keyterms():
    """Curate a short candidate list without altering ASR output."""
    selected = []
    for entry in TERMS:
        selected.append(entry.name)
        if entry.code:
            selected.append(entry.code)
        selected.append(entry.aliases[0])
    return tuple(dict.fromkeys((*selected, *TRAVEL_WORDS)))
