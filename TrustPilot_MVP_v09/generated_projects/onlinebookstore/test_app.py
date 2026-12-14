from app import app, db
from models import Customer, Book, CartItem
from forms import RegistrationForm, LoginForm, AddToCartForm
from utils import validate_phone_number, validate_dob, is_future_date


# Test case: Verify register success.
def test_register_success(client):
    # Test successful registration
    response = client.post('/register', data={
        'full_name': 'John Doe',
        'email': 'john.doe@example.com',
        'phone_number': '1234567890',
        'dob': '1990-01-01',
        'county': 'County',
        'delivery_address': '123 Street'
    })
    assert response.status_code == 201
    assert response.json['message'] == 'Registration successful'


# Test case: Verify register duplicate email.
def test_register_duplicate_email(client):
    # Test duplicate email registration
    client.post('/register', data={
        'full_name': 'John Doe',
        'email': 'john.doe@example.com',
        'phone_number': '1234567890',
        'dob': '1990-01-01',
        'county': 'County',
        'delivery_address': '123 Street'
    })
    response = client.post('/register', data={
        'full_name': 'Jane Doe',
        'email': 'john.doe@example.com',
        'phone_number': '0987654321',
        'dob': '1991-01-01',
        'county': 'County',
        'delivery_address': '456 Street'
    })
    assert response.status_code == 400
    assert 'email' in response.json['errors']


# Test case: Verify register invalid phone number.
def test_register_invalid_phone_number(client):
    # Test invalid phone number registration
    response = client.post('/register', data={
        'full_name': 'John Doe',
        'email': 'john.doe@example.com',
        'phone_number': '123456789',
        'dob': '1990-01-01',
        'county': 'County',
        'delivery_address': '123 Street'
    })
    assert response.status_code == 400
    assert 'phone_number' in response.json['errors']


# Test case: Verify register future dob.
def test_register_future_dob(client):
    # Test future date of birth registration
    response = client.post('/register', data={
        'full_name': 'John Doe',
        'email': 'john.doe@example.com',
        'phone_number': '1234567890',
        'dob': '2025-01-01',
        'county': 'County',
        'delivery_address': '123 Street'
    })
    assert response.status_code == 400
    assert 'dob' in response.json['errors']


# Test case: Verify login success.
def test_login_success(client):
    # Test successful login
    client.post('/register', data={
        'full_name': 'John Doe',
        'email': 'john.doe@example.com',
        'phone_number': '1234567890',
        'dob': '1990-01-01',
        'county': 'County',
        'delivery_address': '123 Street'
    })
    response = client.post('/login', data={
        'email': 'john.doe@example.com',
        'password': 'password'
    })
    assert response.status_code == 200
    assert response.json['message'] == 'Login successful'


# Test case: Verify add to cart success.
def test_add_to_cart_success(client):
    # Test successful add to cart
    client.post('/register', data={
        'full_name': 'John Doe',
        'email': 'john.doe@example.com',
        'phone_number': '1234567890',
        'dob': '1990-01-01',
        'county': 'County',
        'delivery_address': '123 Street'
    })
    client.post('/login', data={
        'email': 'john.doe@example.com',
        'password': 'password'
    })
    response = client.post('/add_to_cart', data={
        'book_id': 1,
        'quantity': 1
    })
    assert response.status_code == 200
    assert response.json['message'] == 'Book added to cart'


# Test case: Verify add to cart invalid book id.
def test_add_to_cart_invalid_book_id(client):
    # Test invalid book ID add to cart
    client.post('/register', data={
        'full_name': 'John Doe',
        'email': 'john.doe@example.com',
        'phone_number': '1234567890',
        'dob': '1990-01-01',
        'county': 'County',
        'delivery_address': '123 Street'
    })
    client.post('/login', data={
        'email': 'john.doe@example.com',
        'password': 'password'
    })
    response = client.post('/add_to_cart', data={
        'book_id': 999,
        'quantity': 1
    })
    assert response.status_code == 400
    assert 'book_id' in response.json['errors']


# Test case: Verify add to cart invalid quantity.
def test_add_to_cart_invalid_quantity(client):
    # Test invalid quantity add to cart
    client.post('/register', data={
        'full_name': 'John Doe',
        'email': 'john.doe@example.com',
        'phone_number': '1234567890',
        'dob': '1990-01-01',
        'county': 'County',
        'delivery_address': '123 Street'
    })
    client.post('/login', data={
        'email': 'john.doe@example.com',
        'password': 'password'
    })
    response = client.post('/add_to_cart', data={
        'book_id': 1,
        'quantity': 0
    })
    assert response.status_code == 400
    assert 'quantity' in response.json['errors']


# Test case: Verify add to cart out of stock.
def test_add_to_cart_out_of_stock(client):
    # Test out of stock add to cart
    client.post('/register', data={
        'full_name': 'John Doe',
        'email': 'john.doe@example.com',
        'phone_number': '1234567890',
        'dob': '1990-01-01',
        'county': 'County',
        'delivery_address': '123 Street'
    })
    client.post('/login', data={
        'email': 'john.doe@example.com',
        'password': 'password'
    })
    response = client.post('/add_to_cart', data={
        'book_id': 1,
        'quantity': 100
    })
    assert response.status_code == 400
    assert 'quantity' in response.json['errors']