"""Regenerate the printable target with reportlab, outside the desktop runtime."""
from pathlib import Path


def write_board(path):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.lib.units import mm
    from reportlab.lib.pagesizes import A4, landscape
    c = Canvas(str(path), pagesize=landscape(A4), invariant=True)
    c.setTitle("SRTPVision | Camera calibration | 25 mm")
    c.setFont("Helvetica-Bold", 10)
    c.drawString(23.5*mm, 199*mm, "SRTPVision   /   CAMERA CALIBRATION")
    c.setFont("Helvetica", 10)
    c.drawRightString(273.5*mm, 199*mm, "9 x 6 inner corners     /     25 mm squares     /     A4 at 100%")
    for row in range(7):
        for col in range(10):
            if (row+col)%2 == 0:
                c.rect((23.5+25*col)*mm, (17.5+25*row)*mm, 25*mm, 25*mm, stroke=0, fill=1)
    c.drawString(23.5*mm, 9*mm, "Print at actual size. Verify the scale before use.")
    c.drawRightString(169*mm, 9*mm, "100 mm")
    for x in (173.5,273.5):
        c.line(x*mm, 8*mm, x*mm, 12*mm)
    c.line(173.5*mm,10*mm,273.5*mm,10*mm)
    c.save()


if __name__ == "__main__":
    write_board(Path(__file__).resolve().parents[1]/"技术设计"/"视觉定位与校准研究"/"SRTP-A4-25mm.pdf")
