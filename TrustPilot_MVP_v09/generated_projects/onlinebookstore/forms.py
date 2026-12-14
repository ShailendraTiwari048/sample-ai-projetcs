from flask_wtf import FlaskForm
from wtforms.validators import DataRequired, Email, Length, EqualTo, ValidationError, NumberRange
from wtforms import StringField, PasswordField, SubmitField, IntegerField
from models import Customer, Book, CartItem
from utils import validate_phone_number, validate_dob, is_future_date

class RegistrationForm(FlaskForm):
    full_name = StringField('Full Name', validators=[DataRequired(), Length(min=2, max=100)])
    email = StringField('Email', validators=[DataRequired(), Email()])
    phone_number = StringField('Phone Number', validators=[DataRequired(), Length(min=10, max=15)])
    dob = StringField('Date of Birth', validators=[DataRequired()])
    county = StringField('County', validators=[DataRequired(), Length(min=2, max=50)])
    delivery_address = StringField('Delivery Address', validators=[Length(max=255)])
    submit = SubmitField('Register')

    def validate_email(self, email):
        customer = Customer.query.filter_by(email=email.data).first()
        if customer:
            raise ValidationError('Email already registered.')

    def validate_phone_number(self, phone_number):
        if not validate_phone_number(phone_number.data):
            raise ValidationError('Invalid phone number.')

    def validate_dob(self, dob):
        if not validate_dob(dob.data):
            raise ValidationError('Invalid date of birth.')

    def validate_county(self, county):
        if not county.data.strip():
            raise ValidationError('County is required.')


class LoginForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])
    password = PasswordField('Password', validators=[DataRequired()])
    submit = SubmitField('Login')


class AddToCartForm(FlaskForm):
    book_id = IntegerField('Book ID', validators=[DataRequired()])
    quantity = IntegerField('Quantity', validators=[DataRequired(), NumberRange(min=1)])
    submit = SubmitField('Add to Cart')

    def validate_book_id(self, book_id):
        book = Book.query.get(book_id.data)
        if not book:
            raise ValidationError('Book not found.')

    def validate_quantity(self, quantity):
        book = Book.query.get(self.book_id.data)
        if quantity.data > book.stock_quantity:
            raise ValidationError('Not enough stock available.')