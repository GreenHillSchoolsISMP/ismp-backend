"""What an officer has to look at before saying yes to a service request.

There are two main groups of service:

* *Do something for me* (a task): someone does a piece of work, such as a
  backup, an account set-up or a letter. The officer needs to see their own
  calendar and workload.
* *Borrow or book*: either a quantity of something from stock (``stock``) or an
  item, vehicle or venue for a time (``booking``).

Every service has one of these three kinds, kept on ``Service.fulfilment_kind``
so it can be changed in Catalogue. This file is where they start from. A
service that is not listed here is a task.
"""

TASK = "task"
STOCK = "stock"
BOOKING = "booking"

KIND_CHOICES = (
    (TASK, "Do something for me"),
    (STOCK, "Borrow or issue from stock (by quantity)"),
    (BOOKING, "Book an item, vehicle or venue (for a time)"),
)

STOCK_SERVICES = frozenset(
    {
        "Borrow IT equipment",
        "Accessories and peripherals",
        "New staff hardware provisioning",
        "Device replacement at end of life",
        "Uniform or sports kit request",
        "Sports and activity equipment request",
        "Textbook or learning material request",
        "New student locker allocation",
        "Individual stationery request",
        "Stationery and printer paper bulk order",
        "Classroom supplies request",
        "Stores issue request",
        "Boarding supplies request",
        "Boarding storage locker assignment",
        "Sickbay supplies request",
        "Medical equipment request",
        "New first-aid box or station",
        "Kitchen supplies and ingredients request",
        "Bulk Dining Hall Requisitions",
        "Ingredients for a practical lesson",
        "Catering equipment loan",
        "Tuck shop stock request",
        "Branded items and merchandise",
        "Request furniture",
        "Additional office furniture allocation",
        "Borrow shared furniture",
        "Replace unserviceable furniture",
        "Borrow projector or screen",
        "Borrow PA system, microphones or speakers",
        "Borrow cables or power adapters",
        "Borrow tents, canopies or gazebos",
        "Borrow whiteboards, flip charts, podiums or lecterns",
        "Borrow display stands or event materials",
        "Replenish washroom supplies",
        "Additional or replacement waste bins",
        "Keys and replacement keys",
        "Safety signage",
        "Beds, mattresses and lockers supply",
    }
)

BOOKING_SERVICES = frozenset(
    {
        "School bus booking for field trip or sport fixture",
        "Overnight or multi-day tour transport",
        "Sports fixture transport with equipment",
        "Transport for a school concert or competition",
        "Pool vehicle for school business",
        "External vehicle hire",
        "Special staff transit/ transfer",
        "Staff shuttle between campuses",
        "Staff transport for school business",
        "Event shuttle",
        "Guest or VIP transport",
        "Transport for a school open day or admissions fair",
        "Transport for a medical appointment",
        "Transport home for a student or staff member",
        "Transport for disability access",
        "Goods delivery or errand",
        "Moving school property",
        "Exam papers and materials transport",
        "Book a computer lab",
        "Student club event space booking",
        "Leaders' training or retreat",
        "Student assembly or event slot",
        "Executive boardroom reservation & catering setup",
        "Exam room and invigilation setup",
        "Staff workshop or training day request",
        "Meeting room / venue booking",
        "Temporary use of school space",
        "Access to restricted rooms or facilities",
        "Dining hall set-up for a special meal",
    }
)


def kind_of(service_name):
    """The starting kind for a service, by its name."""
    if service_name in STOCK_SERVICES:
        return STOCK
    if service_name in BOOKING_SERVICES:
        return BOOKING
    return TASK
