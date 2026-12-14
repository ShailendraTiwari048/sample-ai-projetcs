from flask import Flask, request, jsonify
from models import db, Customer, Book, CartItem
from forms import RegistrationForm, LoginForm, AddToCartForm
from utils import validate_phone_number, validate_dob, is_future_date

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///books.db'
db.init_app(app)

@app.route('/register', methods=['POST'])
def register():
    form = RegistrationForm(request.form)
    if form.validate():
        customer = Customer(
            full_name=form.full_name.data,
            email=form.email.data,
            phone_number=form.phone_number.data,
            dob=form.dob.data,
            county=form.county.data,
            delivery_address=form.delivery_address.data
        )
        db.session.add(customer)
        db.session.commit()
        return jsonify({'message': 'Registration successful'}), 201
    return jsonify({'errors': form.errors}), 400

@app.route('/login', methods=['POST'])
def login():
    form = LoginForm(request.form)
    if form.validate():
        # Authentication logic here
        return jsonify({'message': 'Login successful'}), 200
    return jsonify({'errors': form.errors}), 400

@app.route('/add_to_cart', methods=['POST'])
def add_to_cart():
    form = AddToCartForm(request.form)
    if form.validate():
        # Add to cart logic here
        return jsonify({'message': 'Book added to cart'}), 200
    return jsonify({'errors': form.errors}), 400

if __name__ == '__main__':
    app.run(debug=True)