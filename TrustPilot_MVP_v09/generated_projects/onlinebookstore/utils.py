from datetime import datetime


def validate_phone_number(phone_number):
    return phone_number.isdigit() and len(phone_number) == 10


def validate_dob(dob):
    try:
        datetime.strptime(dob, '%Y-%m-%d')
        return True
    except ValueError:
        return False


def is_future_date(dob):
    dob_date = datetime.strptime(dob, '%Y-%m-%d')
    return dob_date > datetime.now()