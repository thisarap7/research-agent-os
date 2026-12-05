"""Seeded SYNTHETIC annotated notes (invented names) for measuring detector recall.
Gold = identifier strings that must not survive scrubbing. 'keep' = clinical strings that must survive."""
from __future__ import annotations
import random

FIRST = ["Nimal", "Kamal", "Sunil", "Priyanka", "Kavitha", "Ruwan", "Mohamed", "Nadeesha", "Thilini", "Rajan",
         "Ayesha", "Saman", "Dilani", "Arun", "Fathima", "Chaminda", "Sivakumar", "Malini", "Pradeep", "Shanika"]
LAST = ["Perera", "Silva", "Fernando", "Jayawardena", "Selvarajah", "Wickramasinghe", "Rizwan", "Gunasekara",
        "Bandara", "Kumaran", "Hameed", "Dissanayake", "Rathnayake", "Mohanraj", "Senanayake"]
STREETS = ["Galle Road", "Temple Lane", "Lake Mawatha", "Station Road", "Park Street", "Flower Place"]
TOWNS = ["Kandy", "Matara", "Negombo", "Kurunegala", "Jaffna", "Colombo"]
CLIN = ["Day {d} fever", "platelets {p}k", "Dengue NS1 positive", "HCT {h}%", "critical phase", "Ringer lactate 1.5 ml/kg/hr"]

# each template: (text, [(kind,gold_slot)...]) ; slots: {P1},{P2} persons, {ADDR}, {BHT}, {NIC}, {PH}
TEMPLATES = [
    "{P1} presented with {c1}. Wife, {P2}, at bedside. {c2}.",
    "Informant: {P2}. {c1}; {c2}. Lives at {ADDR}.",
    "Seen by Dr {P2}. {P1} (father) reports {c1}. {c2}.",
    "{c1}. Next of kin: {P2}, contact {PH}. NIC {NIC}. BHT {BHT}.",
    "Mrs {L1} accompanied the child. {c1}; {c2}. Referred from {T}.",
    "Neighbour {P2} brought patient. {c1}. {c2}. Address No. 12/3, {ST}, {T}.",
    "{c1}. His son {F2} called twice. {c2}.",
    "Mr {L1} was reviewed. {c1}. {c2}.",
]


def make(n: int = 300, seed: int = 7) -> list[dict]:
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        f1, l1, f2, l2 = rnd.choice(FIRST), rnd.choice(LAST), rnd.choice(FIRST), rnd.choice(LAST)
        slots = dict(P1=f"{f1} {l1}", P2=f"{f2} {l2}", L1=l1, F2=f2, ST=rnd.choice(STREETS), T=rnd.choice(TOWNS),
                     BHT=f"{rnd.randint(100,9999)}/26", NIC=str(rnd.randint(10**11, 10**12 - 1)),
                     PH=f"07{rnd.randint(0,8)}{rnd.randint(1000000,9999999)}")
        slots["ADDR"] = f"No. {rnd.randint(1,99)}, {slots['ST']}, {slots['T']}"
        clin = [c.format(d=rnd.randint(2, 7), p=rnd.randint(20, 150), h=rnd.randint(35, 50)) for c in rnd.sample(CLIN, 2)]
        tpl = TEMPLATES[i % len(TEMPLATES)]
        text = tpl.format(c1=clin[0], c2=clin[1], **slots)
        gold = []
        if "{P1}" in tpl: gold.append(("PERSON", slots["P1"]))
        if "{P2}" in tpl: gold.append(("PERSON", slots["P2"]))
        if "{L1}" in tpl: gold.append(("PERSON", slots["L1"]))
        if "{F2}" in tpl: gold.append(("PERSON", slots["F2"]))
        if "{ADDR}" in tpl: gold.append(("ADDRESS", slots["ADDR"]))
        if "{ST}" in tpl: gold.append(("ADDRESS", slots["ST"]))
        if "{BHT}" in tpl: gold.append(("BHT", slots["BHT"]))
        if "{NIC}" in tpl: gold.append(("NIC", slots["NIC"]))
        if "{PH}" in tpl: gold.append(("PHONE", slots["PH"]))
        out.append({"text": text, "gold": gold, "keep": clin})
    return out
