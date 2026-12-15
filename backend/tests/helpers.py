FULL_CAPS = ["completed_transactions", "line_items", "deletion_events", "void_events", "line_void_events",
             "refund_events", "discount_events", "drawer_events", "manager_auth", "operator_ids", "reconciliation",
             "modification_events"]
EVENT_MAPPING = {
    "columns": {"transaction_id": "txn", "location_id": "store", "register_id": "till", "operator_id": "staff",
                "event_type": "event", "event_time": "time", "payment_method": "payment", "gross_amount": "total",
                "gst_amount": "gst", "refund_amount": "refund", "product_name": "item", "product_quantity": "qty",
                "product_amount": "line", "manager_authorization": "manager", "void_reason": "reason"},
    "timezone": "Australia/Sydney",
}
HEADER = "txn,store,till,staff,event,time,payment,total,gst,refund,item,qty,line,manager,reason\n"
# Tuesday 3 March 2026 (AEDT, UTC+11)
SAMPLE = HEADER + "\n".join([
    "T1,S1,R1,E1,CREATED,03/03/2026 12:00:00,Cash,,,,1/4 Chicken & Chips,1,14.90,,",
    "T1,S1,R1,E1,CREATED,03/03/2026 12:00:00,Cash,,,,Soft Drink,1,4.80,,",
    "T1,S1,R1,E1,COMPLETED,03/03/2026 12:01:00,Cash,19.70,1.79,,,,,,",
    "T2,S1,R1,E2,CREATED,03/03/2026 12:05:00,Cash,,,,Whole Chicken,1,22.90,,",
    "T2,S1,R1,E2,DELETED,03/03/2026 12:06:30,Cash,22.90,,,,,,,Customer left",
    "T3,S1,R1,E1,COMPLETED,03/03/2026 13:00:00,EFTPOS,11.90,1.08,,Chicken Burger,1,11.90,,",
]) + "\n"
