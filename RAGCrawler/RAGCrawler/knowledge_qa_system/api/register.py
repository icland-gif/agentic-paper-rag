from flask import Blueprint, request, render_template, current_app, jsonify
from .account import _ensure_user_indexes, _get_db_conn, hash_password

register = Blueprint('register', __name__)

@register.route('/register', methods=['GET','POST'])
def register_user():
    if request.method=='GET':
        return render_template('register.html')
    account = request.form.get('account')
    password = request.form.get('password')

    if not account or not password:
        return jsonify({'success': False, 'message': '注册失败：用户名或密码不能为空'}), 400

    conn = _get_db_conn()
    cursor = conn.cursor()
    cursor.execute('select account from user where account=%s limit 1',(account,))
    if cursor.fetchone():
        cursor.close()
        conn.close()
        return jsonify({'success': False, 'message': '注册失败：用户名已存在'}), 409

    hashed_password = hash_password(password)
    cursor.execute('insert into user (account,password,user) values (%s,%s,%s)',(account, hashed_password, 'user'))
    conn.commit()
    cursor.close()
    conn.close()
    return jsonify({'success': True, 'message': '注册成功'}), 201
