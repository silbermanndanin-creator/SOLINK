"""Puts two scheduled-report emails (Lightspeed Sales Feed CSV, Deleted Orders in a zip) into a test IMAP mailbox,
for e2e/email.js. Synthetic rows in the real column layout.
Usage: python e2e/email_fixture.py HOST PORT USER PASSWORD CA_FILE
"""
import imaplib
import io
import ssl
import sys
import time
import zipfile
from datetime import date, timedelta
from email.message import EmailMessage

host, port, user, password, ca = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5]
day = (date.today() - timedelta(days=1)).isoformat()
stamp = str(int(time.time()))[-6:]
sales = f'''"SaleID","SaleNo","SaleDate","SiteName","TerminalName","CustomerName","Operator","Notes","LinkedSaleID","Net Amount","Tax Amount","Tip","Total"
7{stamp}01,"Order-1 x","{day} 12:18:02","Demo","POS 1","","* STAFF *","","",16.27,1.63,0,17.9
7{stamp}02,"Order-2 x","{day} 12:20:00","Demo","POS 2","Alex Example","Admin","Alex Example. Red Status","",93.24,9.31,0,102.55
'''
deleted = f'''Sale Number,Table Number,Order Opened Time,Order Opened Staff Name,Register - Order Opened,Order Deleted Time,Order Deleted Staff Name,Register - Order Deleted,Deleted Order Value (ex. tax),Deleted Order Value (tax),Deleted Order Value (inc. tax)
Order-98 {stamp},,{day} 17:17:18,* STAFF *,POS 3,{day} 17:23:26,* STAFF *,POS 3,$16.27,$1.63,$17.90
'''
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("list_of_all_deleted_orders.csv", deleted)
m = imaplib.IMAP4(host, port)
m.starttls(ssl_context=ssl.create_default_context(cafile=ca))
m.login(user, password)
for name, data, sub in (("sales_feed.csv", sales.encode(), "csv"), ("deleted_orders.zip", buf.getvalue(), "zip")):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = "Lightspeed <noreply@lightspeed.example>", user, f"Scheduled: {name}"
    msg.set_content("Scheduled report attached.")
    msg.add_attachment(data, maintype="text" if sub == "csv" else "application", subtype=sub, filename=name)
    m.append("INBOX", None, imaplib.Time2Internaldate(time.time()), msg.as_bytes())
m.logout()
print("delivered 2 report emails")
