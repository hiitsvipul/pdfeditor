"""Creates sample.pdf, with text, a photo-like image and a vector chart."""
import pymupdf

doc = pymupdf.open()
page = doc.new_page(width=595, height=842)
page.insert_text((60, 80), "Quarterly Sales Report", fontsize=24, fontname="hebo", color=(0.1, 0.2, 0.5))
page.insert_text((60, 120), "Total revenue for the quarter was 4.2 lakh rupees.", fontsize=12)
page.insert_text((60, 138), "Orders grew steadily across all three months.", fontsize=12)

pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 120), False)
pix.set_rect(pix.irect, (90, 160, 210))
pix.set_rect(pymupdf.IRect(0, 75, 200, 120), (80, 140, 80))
pix.set_rect(pymupdf.IRect(130, 15, 170, 55), (250, 210, 70))
page.insert_image(pymupdf.Rect(60, 170, 260, 290), pixmap=pix)

shape = page.new_shape()
shape.draw_line((60, 500), (330, 500))
shape.draw_line((60, 500), (60, 340))
shape.finish(color=(0, 0, 0), width=1.2)
for i, height in enumerate((70, 105, 140)):
    x = 90 + i * 80
    shape.draw_rect(pymupdf.Rect(x, 500 - height, x + 45, 500))
    shape.finish(color=None, fill=(0.14, 0.34, 0.84))
shape.commit()
for i, month in enumerate(("Oct", "Nov", "Dec")):
    page.insert_text((102 + i * 80, 492), month, fontsize=10, color=(1, 1, 1))

doc.save("sample.pdf", garbage=3, deflate=True)
print("sample.pdf created")
