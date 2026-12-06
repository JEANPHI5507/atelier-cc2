"""Two clearly different model colours never melt into one spool without a word (Maxijet: yellow, orange, red)."""

from elegoo_lab import spools

TRAYS = [
    {"pos": 0, "color": "#D22630", "filament_name": "Silk Rouge Noël", "type": "PLA"},
    {"pos": 1, "color": "#F2A900", "filament_name": "Silk Or", "type": "PLA"},
    {"pos": 2, "color": "#DBF47A", "type": "PLA"},
    {"pos": 3, "color": "#E9E9E7", "filament_name": "Silk Blanc", "type": "PLA"},
]
MAXIJET = [
    {"index": 1, "hex": "#F7D038", "share": 55.6},
    {"index": 2, "hex": "#F28A25", "share": 24.8},
    {"index": 3, "hex": "#D93A2B", "share": 19.6},
]


def test_orange_sharing_the_gold_spool_with_yellow_is_flagged():
    lost = spools.merged(MAXIJET, TRAYS)
    assert [m["colour"]["hex"] for m in lost] == ["#F28A25"]
    w = spools.merged_warnings(lost)[0]
    assert w.startswith("L'orange du modèle") and "bobine 2" in w and "charge de l'orange" in w
    assert "orange" in spools.to_load(MAXIJET, TRAYS)


def test_each_colour_keeps_its_own_spool_when_kept_apart():
    r = spools.match(MAXIJET, TRAYS)
    assert len(set(r["mapping"].values())) == 3


def test_shades_of_one_colour_may_share_a_spool():
    shades = [
        {"index": 1, "hex": "#F7D038", "share": 60.0},
        {"index": 2, "hex": "#F2C030", "share": 40.0},
    ]
    assert spools.merged(shades, TRAYS) == []
