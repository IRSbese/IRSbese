# Корзина, доставка и безопасное оформление заказа.
import sqlite3
import secrets
from flask import Blueprint, render_template, request, redirect, url_for, session, flash, current_app
from app.db import get_db
from app.helpers import cart_rows, login_required, persist_cart

cart_bp = Blueprint('cart', __name__)


def _save_cart(cart):
    session['cart'] = cart
    session.modified = True
    if session.get('user_id'):
        persist_cart(session['user_id'])


def _checkout_context(rows, total, form_errors=None, values=None, addresses=None):
    db = get_db()
    user = db.execute('SELECT name, phone FROM users WHERE id=?', (session['user_id'],)).fetchone()
    if addresses is None:
        addresses = db.execute(
            'SELECT id, address FROM delivery_addresses WHERE user_id=? ORDER BY created_at DESC, id DESC',
            (session['user_id'],)
        ).fetchall()
    if not session.get('checkout_token'):
        session['checkout_token'] = secrets.token_urlsafe(32)
    values = values or {}
    return render_template(
        'pages/checkout.html', rows=rows, total=total,
        form_errors=form_errors or {}, values=values, addresses=addresses,
        profile_name=user['name'] if user else '',
        profile_phone=user['phone'] if user else '',
        checkout_token=session['checkout_token']
    )


@cart_bp.route('/cart')
def cart():
    rows, total = cart_rows()
    return render_template('pages/cart.html', rows=rows, total=total)


@cart_bp.route('/cart/add/<int:product_id>', methods=['POST'])
def add_to_cart(product_id):
    product = get_db().execute(
        "SELECT id,stock FROM products WHERE id=? AND active=1 AND moderation_status='approved' AND is_adult=0", (product_id,)
    ).fetchone()
    if not product or product['stock'] < 1:
        flash('Товар сейчас недоступен.', 'error')
        return redirect(url_for('catalog.catalog'))
    cart = session.get('cart', {})
    key = str(product_id)
    try:
        old_quantity = int(cart.get(key, 0))
    except (TypeError, ValueError):
        old_quantity = 0
    cart[key] = min(old_quantity + 1, product['stock'], 99)
    _save_cart(cart)
    flash('Товар добавлен в корзину.', 'success')
    return redirect(url_for('cart.cart'))


@cart_bp.route('/cart/update', methods=['POST'])
def update_cart():
    updated = {}
    invalid_quantity = False
    for key, value in request.form.items():
        if key.startswith('qty_') and key[4:].isdigit():
            product_id = int(key[4:])
            try:
                quantity = int(value)
            except (TypeError, ValueError):
                quantity = 0
            product = get_db().execute(
                "SELECT stock FROM products WHERE id=? AND active=1 AND moderation_status='approved' AND is_adult=0", (product_id,)
            ).fetchone()
            if not product or product['stock'] < 1:
                continue
            if quantity < 1:
                invalid_quantity = True
                continue
            updated[str(product_id)] = min(quantity, product['stock'], 99)
    if invalid_quantity:
        flash('Количество товара должно быть не меньше 1. Корзина не изменена.', 'error')
        return redirect(url_for('cart.cart'))
    _save_cart(updated)
    flash('Корзина обновлена.', 'success')
    return redirect(url_for('cart.cart'))


@cart_bp.route('/cart/remove/<int:product_id>', methods=['POST'])
def remove_from_cart(product_id):
    cart = session.get('cart', {})
    cart.pop(str(product_id), None)
    _save_cart(cart)
    flash('Товар удалён из корзины.', 'info')
    return redirect(url_for('cart.cart'))


@cart_bp.route('/cart/increase/<int:product_id>', methods=['POST'])
def increase_cart(product_id):
    db = get_db()
    product = db.execute(
        "SELECT stock FROM products WHERE id=? AND active=1 AND moderation_status='approved' AND is_adult=0", (product_id,)
    ).fetchone()
    cart = session.get('cart', {})
    key = str(product_id)
    if not product or product['stock'] < 1:
        cart.pop(key, None)
        flash('Товар закончился или больше недоступен.', 'warning')
    else:
        try:
            old_qty = max(0, int(cart.get(key, 0)))
        except (TypeError, ValueError):
            old_qty = 0
        if old_qty >= min(product['stock'], 99):
            flash('Нельзя добавить больше: достигнут остаток на складе.', 'info')
        else:
            cart[key] = old_qty + 1
    _save_cart(cart)
    return redirect(url_for('cart.cart'))


@cart_bp.route('/cart/decrease/<int:product_id>', methods=['POST'])
def decrease_cart(product_id):
    cart = session.get('cart', {})
    key = str(product_id)
    try:
        old_qty = max(0, int(cart.get(key, 0)))
    except (TypeError, ValueError):
        old_qty = 0
    if old_qty > 1:
        cart[key] = old_qty - 1
    else:
        cart.pop(key, None)
    _save_cart(cart)
    return redirect(url_for('cart.cart'))


@cart_bp.route('/cart/clear', methods=['POST'])
def clear_cart():
    _save_cart({})
    flash('Корзина очищена.', 'info')
    return redirect(url_for('cart.cart'))


@cart_bp.route('/checkout', methods=['GET', 'POST'])
@login_required
def checkout():
    rows, total = cart_rows()
    if not rows:
        flash('Корзина пуста.', 'info')
        return redirect(url_for('catalog.catalog'))
    db = get_db()
    if request.method == 'POST':
        submitted_token = request.form.get('checkout_token', '')
        if not submitted_token or submitted_token != session.get('checkout_token'):
            flash('Эта форма уже устарела. Обновите страницу и проверьте, не был ли заказ уже создан.', 'warning')
            return redirect(url_for('cart.checkout'))
        existing = db.execute('SELECT id,status FROM orders WHERE checkout_token=? AND user_id=?',
                              (submitted_token, session['user_id'])).fetchone()
        if existing:
            session.pop('checkout_token', None)
            flash(f'Этот заказ уже создан: №{existing["id"]}. Повторно оформлять его не нужно.', 'info')
            return redirect(url_for('account.account'))

        name = request.form.get('name', '').strip()[:100]
        phone = request.form.get('phone', '').strip()[:40]
        address_id = request.form.get('address_id', '').strip()
        address = request.form.get('address', '').strip()[:250]
        if address_id:
            saved = db.execute('SELECT address FROM delivery_addresses WHERE id=? AND user_id=?',
                               (address_id, session['user_id'])).fetchone()
            if saved:
                address = saved['address']
            else:
                address = ''
        delivery_method = request.form.get('delivery_method', 'Курьер')
        comment = request.form.get('comment', '').strip()[:500]
        values = {'name': name, 'phone': phone, 'address': address,
                  'delivery_method': delivery_method, 'address_id': address_id}
        if not name or not phone or not address or delivery_method not in ('Курьер', 'Самовывоз'):
            form_errors = {
                'name': 'Укажите имя.' if not name else '',
                'phone': 'Укажите телефон.' if not phone else '',
                'address': 'Выберите сохранённый адрес или укажите новый.' if not address else '',
                'delivery': 'Выберите способ доставки.' if delivery_method not in ('Курьер', 'Самовывоз') else ''
            }
            flash('Проверьте поля заказа.', 'error')
            return _checkout_context(rows, total, form_errors, values)

        try:
            db.execute('BEGIN IMMEDIATE')
            fresh_rows = []
            actual_total = 0
            for row in rows:
                product = db.execute(
                    "SELECT * FROM products WHERE id=? AND active=1 AND moderation_status='approved' AND is_adult=0",
                    (row['product']['id'],)
                ).fetchone()
                if not product or product['stock'] < row['quantity']:
                    raise ValueError('Недостаточно товара на складе: ' + row['product']['name'])
                actual_total += round(float(product['price']) * row['quantity'], 2)
                fresh_rows.append((product, row['quantity']))
            status = 'Ожидает оплаты' if current_app.config.get('PAYMENTS_ENABLED') else 'Новый'
            cur = db.execute(
                '''INSERT INTO orders(user_id,total,status,customer_name,phone,address,delivery_method,comment,checkout_token)
                   VALUES(?,?,?,?,?,?,?,?,?)''',
                (session['user_id'], actual_total, status, name, phone, address, delivery_method, comment, submitted_token)
            )
            order_id = cur.lastrowid
            for product, quantity in fresh_rows:
                changed = db.execute(
                    'UPDATE products SET stock=stock-? WHERE id=? AND stock>=?',
                    (quantity, product['id'], quantity)
                )
                if changed.rowcount != 1:
                    raise ValueError('Остаток товара изменился. Обновите корзину и попробуйте ещё раз.')
                db.execute(
                    '''INSERT INTO order_items(order_id,product_id,product_name,price,quantity)
                       VALUES(?,?,?,?,?)''',
                    (order_id, product['id'], product['name'], product['price'], quantity)
                )
            if request.form.get('save_address') == '1':
                db.execute('INSERT OR IGNORE INTO delivery_addresses(user_id,address) VALUES(?,?)',
                           (session['user_id'], address))
            db.execute('DELETE FROM cart_items WHERE user_id=?', (session['user_id'],))
            db.commit()
        except ValueError as error:
            db.rollback()
            flash(str(error), 'error')
            return redirect(url_for('cart.cart'))
        except sqlite3.IntegrityError:
            db.rollback()
            flash('Заказ не был создан из-за конфликта данных. Обновите страницу: если заказ уже появился в истории, повторять оформление не нужно.', 'warning')
            return redirect(url_for('account.account'))
        except sqlite3.OperationalError:
            db.rollback()
            flash('База данных временно занята. Заказ не подтверждён. Обновите страницу и повторите попытку один раз.', 'error')
            return redirect(url_for('cart.checkout'))
        except Exception:
            db.rollback()
            raise

        session['cart'] = {}
        session.pop('checkout_token', None)
        session.modified = True
        if current_app.config.get('PAYMENTS_ENABLED'):
            flash(f'Заказ №{order_id} создан. Перейдите к оплате.', 'success')
            return redirect(url_for('payments.payment_page', order_id=order_id))
        flash(f'Заказ №{order_id} оформлен. Способ оплаты согласовывается отдельно.', 'success')
        return redirect(url_for('account.account'))
    return _checkout_context(rows, total)
