"""Public Sans ships on Google Fonts only as a variable font (PublicSans[wght].ttf). LibreOffice 7.4 and PowerPoint
want static Regular and Bold files, so this cuts the two instances and gives them the family name "Public Sans".
Needs fontTools (pip install fonttools; the ops-ai venv does not have it).

    python3 static_public_sans.py "PublicSans[wght].ttf"      writes PublicSans-Regular.ttf and PublicSans-Bold.ttf here
"""
import sys
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont
src, = sys.argv[1:2]
for name, w in (("Regular", 400), ("Bold", 700)):
    f = TTFont(src)
    inst = instantiateVariableFont(f, {"wght": w}, updateFontNames=True)
    # make family/style names explicit
    for rec in inst["name"].names:
        if rec.nameID == 1: rec.string = "Public Sans"
        if rec.nameID == 2: rec.string = name
        if rec.nameID == 4: rec.string = f"Public Sans {name}" if name != "Regular" else "Public Sans"
        if rec.nameID == 6: rec.string = f"PublicSans-{name}"
    inst["OS/2"].usWeightClass = w
    if name == "Bold":
        inst["OS/2"].fsSelection = (inst["OS/2"].fsSelection & ~0x40) | 0x20
        inst["head"].macStyle |= 1
    else:
        inst["OS/2"].fsSelection = (inst["OS/2"].fsSelection & ~0x20) | 0x40
    inst.save(f"PublicSans-{name}.ttf")
    print("wrote", name)
