import datetime
import os
import uuid
from pathlib import Path

import pymysql
from dotenv import load_dotenv
from flask import Flask, flash, render_template, request, redirect, url_for, session

load_dotenv(Path(__file__).resolve().with_name('.env'))


def get_required_env(name):
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f'缺少环境变量 {name}，请检查 codes/.env 文件。')
    return value


app = Flask(__name__)
app.secret_key = get_required_env('SECRET_KEY')
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax'
)

# 修改登录认证相关逻辑时递增此版本，可让部署前遗留的会话重新登录一次。
APP_SESSION_VERSION = 'owner-registration-v1'


@app.before_request
def clear_stale_session():
    if session.get('username') and session.get('auth_version') != APP_SESSION_VERSION:
        session.clear()

def get_db_connection():
    return pymysql.connect(
        host=os.getenv('DB_HOST', '127.0.0.1'),
        port=int(os.getenv('DB_PORT', '3306')),
        user=os.getenv('DB_USER', 'root'),
        password=get_required_env('DB_PASSWORD'),
        database=os.getenv('DB_NAME', 'propertydb'),
        charset=os.getenv('DB_CHARSET', 'utf8mb4')
    )


def fetch_owner_rooms(cursor, owner_id):
    cursor.callproc('sp_get_owner_rooms', (owner_id,))
    return cursor.fetchall()


# 1. 登录页面
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']

        db = get_db_connection()
        cursor = db.cursor(pymysql.cursors.DictCursor)
        try:
            cursor.callproc('sp_login', (username, password))
            user = cursor.fetchone()
        except Exception as e:
            return f"<h3>登录验证失败！</h3><p>{e}</p><a href='/login'>返回登录</a>"
        finally:
            cursor.close()
            db.close()

        if user:
            session.clear()
            session['username'] = username
            session['role'] = user['role']
            session['related_id'] = user['related_id']
            session['auth_version'] = APP_SESSION_VERSION

            if user['role'] == 'admin':
                return redirect(url_for('index'))
            elif user['role'] == 'worker':
                return redirect(url_for('worker_dashboard'))
            elif user['role'] == 'owner':
                # 业主登录后暂无页面，先引导去首页（虽然首页有拦截，但业主属于合法登录）
                return redirect(url_for('owner_dashboard'))
            else:
                return redirect(url_for('login'))
        else:
            return render_template('login.html', error='账号或密码错误，请重试！')

    return render_template('login.html')

# 2. 首页（业主列表）
@app.route('/')
def index():
    if 'username' not in session:
        return redirect(url_for('login'))

    # 如果工人强行访问首页，踢回工人台
    if session.get('role') == 'worker':
        return redirect(url_for('worker_dashboard'))
    if session.get('role') == 'owner':
        return redirect(url_for('owner_dashboard'))

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc('sp_get_all_owners')
        owners = cursor.fetchall()
        cursor.callproc('sp_get_pending_registrations')
        pending_registration_count = len(cursor.fetchall())
    except Exception as e:
        return f"<h3>业主列表加载失败！</h3><p>{e}</p><a href='/logout'>返回登录</a>"
    finally:
        cursor.close()
        db.close()
    
    return render_template(
        'index.html',
        owners=owners,
        current_user=session['username'],
        pending_registration_count=pending_registration_count
    )


# 3. 业主注册申请
@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        owner_name = request.form.get('owner_name', '').strip()
        phone = request.form.get('phone', '').strip()
        gender = request.form.get('gender', '').strip()

        if not owner_name or not phone or gender not in ('男', '女'):
            flash('请完整填写姓名、手机号和性别。', 'danger')
            return render_template('register.html', form=request.form)

        db = get_db_connection()
        cursor = db.cursor(pymysql.cursors.DictCursor)
        try:
            reg_id = 'REQ-' + uuid.uuid4().hex[:12].upper()
            cursor.callproc(
                'sp_submit_registration',
                (reg_id, owner_name, phone, gender)
            )
            db.commit()
        except Exception as e:
            db.rollback()
            error_message = f'注册申请提交失败：{e}'
            flash(error_message, 'danger')
            return render_template(
                'register.html',
                form=request.form,
                error=error_message
            )
        finally:
            cursor.close()
            db.close()

        flash('注册申请已提交，请等待管理员审核。', 'success')
        return redirect(url_for('login'))

    return render_template('register.html')


# 4. 管理员查看注册申请
@app.route('/registration_requests')
def registration_requests():
    if 'username' not in session or session.get('role') != 'admin':
        return "无权限访问！"

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc('sp_get_pending_registrations')
        requests = cursor.fetchall()
        for item in requests:
            item['status'] = '待审核'
    except Exception as e:
        return f"<h3>注册申请加载失败！</h3><p>{e}</p><a href='/logout'>返回登录</a>"
    finally:
        cursor.close()
        db.close()

    return render_template(
        'registration_requests.html',
        requests=requests,
        current_user=session['username']
    )


# 5. 管理员审核通过注册申请
@app.route('/registration_requests/<reg_id>/approve', methods=['POST'])
def approve_registration(reg_id):
    if 'username' not in session or session.get('role') != 'admin':
        return "无权限访问！"

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc('sp_get_pending_registrations')
        pending_registrations = cursor.fetchall()
        registration = next(
            (item for item in pending_registrations if item['reg_id'] == reg_id),
            None
        )

        if not registration:
            flash('找不到该注册申请，或该申请已经处理。', 'warning')
            return redirect(url_for('registration_requests'))

        cursor.callproc('sp_get_all_owners')
        owners = cursor.fetchall()
        if any(owner['phone'] == registration['phone'] for owner in owners):
            flash('该手机号已经登记为业主，无法重复通过。', 'danger')
            return redirect(url_for('registration_requests'))

        cursor.callproc('sp_approve_registration', (reg_id,))
        db.commit()
    except Exception as e:
        db.rollback()
        flash(f'审核处理失败，请检查数据后重试。系统报错：{e}', 'danger')
        return redirect(url_for('registration_requests'))
    finally:
        cursor.close()
        db.close()

    flash(
        '审核通过。业主登录账号为手机号，初始密码为 123456。',
        'success'
    )
    return redirect(url_for('registration_requests'))


# 管理员查看车位申请
@app.route('/parking_requests')
def parking_requests():
    if 'username' not in session or session.get('role') != 'admin':
        return "无权限访问！"

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc('sp_get_parking_requests')
        requests = cursor.fetchall()
    except Exception as e:
        return f"<h3>车位申请加载失败！</h3><p>{e}</p><a href='/logout'>返回登录</a>"
    finally:
        cursor.close()
        db.close()

    return render_template(
        'parking_requests.html',
        requests=requests,
        current_user=session['username']
    )


# 管理员审核通过车位申请
@app.route('/parking_requests/<req_id>/approve', methods=['POST'])
def approve_parking_request(req_id):
    if 'username' not in session or session.get('role') != 'admin':
        return "无权限访问！"

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc('sp_approve_parking_request', (req_id,))
        db.commit()
    except Exception as e:
        db.rollback()
        flash(f'车位申请审核失败：{e}', 'danger')
        return redirect(url_for('parking_requests'))
    finally:
        cursor.close()
        db.close()

    flash('车位申请审核通过。', 'success')
    return redirect(url_for('parking_requests'))


# 管理员查看房产绑定申请
@app.route('/room_requests')
def room_requests():
    if 'username' not in session or session.get('role') != 'admin':
        return "无权限访问！"

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc('sp_get_room_requests')
        requests = cursor.fetchall()
    except Exception as e:
        return f"<h3>房产申请加载失败！</h3><p>{e}</p><a href='/logout'>返回登录</a>"
    finally:
        cursor.close()
        db.close()

    return render_template(
        'room_requests.html',
        requests=requests,
        current_user=session['username']
    )


# 管理员审核通过房产绑定申请
@app.route('/room_requests/<req_id>/approve')
def approve_room_request(req_id):
    if 'username' not in session or session.get('role') != 'admin':
        return "无权限访问！"

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc('sp_approve_room_request', (req_id,))
        db.commit()
    except Exception as e:
        db.rollback()
        flash(f'房产申请审核失败：{e}', 'danger')
        return redirect(url_for('room_requests'))
    finally:
        cursor.close()
        db.close()

    flash('房产绑定申请审核通过。', 'success')
    return redirect(url_for('room_requests'))


# 管理员消息收件箱
@app.route('/admin_inbox')
def admin_inbox():
    if 'username' not in session or session.get('role') != 'admin':
        return "无权限访问！"

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc('sp_get_admin_messages')
        messages = cursor.fetchall()
    except Exception as e:
        return f"<h3>管理员消息加载失败！</h3><p>{e}</p><a href='/logout'>返回登录</a>"
    finally:
        cursor.close()
        db.close()

    return render_template(
        'admin_inbox.html',
        messages=messages,
        current_user=session['username']
    )


# 6. 新增业主
@app.route('/add_owner', methods=['GET', 'POST'])
def add_owner():
    if 'username' not in session or session.get('role') != 'admin':
        return "无权限访问！"

    # 用户提交后，执行以下代码
    if request.method == 'POST':
        owner_name = request.form['owner_name']
        phone = request.form['phone']
        gender = request.form['gender']
        owner_id = 'U-' + str(int(datetime.datetime.now().timestamp())) #按照时间戳相关算法生成id
        
        db = get_db_connection()
        cursor = db.cursor(pymysql.cursors.DictCursor)
        try:
            cursor.callproc(
                'sp_add_owner',
                (owner_id, owner_name, phone, gender)
            )
            db.commit()
        except Exception as e:
            db.rollback()
            return f"<h3>添加失败！可能是手机号重复。</h3><p>{e}</p><a href='/add_owner'>返回</a>"
        finally:
            cursor.close()
            db.close()
        return redirect(url_for('index'))
        
    return render_template('add_owner.html')

# 7. 修改业主
@app.route('/edit_owner/<owner_id>', methods=['GET', 'POST'])
def edit_owner(owner_id):
    if 'username' not in session or session.get('role') != 'admin':
        return "无权限访问！"

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)

    if request.method == 'POST':
        owner_name = request.form['owner_name']
        phone = request.form['phone']
        gender = request.form['gender']

        try:
            cursor.callproc(
                'sp_update_owner',
                (owner_id, owner_name, phone, gender)
            )
            db.commit()
            return redirect(url_for('index'))
        except Exception as e:
            db.rollback()
            return f"<h3>修改失败！可能是手机号重复。</h3><p>{e}</p><a href='/'>返回</a>"
        finally:
            cursor.close()
            db.close()

    try:
        cursor.callproc('sp_get_owner_by_id', (owner_id,))
        owner = cursor.fetchone()
    except Exception as e:
        return f"<h3>业主信息加载失败！</h3><p>{e}</p><a href='/'>返回</a>"
    finally:
        cursor.close()
        db.close()

    if not owner:
        return "找不到该业主！"

    return render_template('edit_owner.html', owner=owner)

# 8. 删除业主
@app.route('/delete_owner/<owner_id>')
def delete_owner(owner_id):
    if 'username' not in session or session.get('role') != 'admin':
        return "无权限访问！"

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc('sp_delete_owner', (owner_id,))
        db.commit()
    except Exception as e:
        db.rollback()
        return f"<h3>删除失败！数据一致性保护生效。</h3><p>该业主名下可能还有房屋，请先去房屋表删除他的房子！</p><p>系统报错：{e}</p><a href='/'>返回</a>"
    finally:
        cursor.close()
        db.close()

    return redirect(url_for('index'))

# 9. 工人工作台
@app.route('/worker_dashboard')
def worker_dashboard():
    if 'username' not in session or session.get('role') != 'worker':
        return "<h3>越权访问！只有维修工才能进入此页面。</h3><a href='/login'>返回登录</a>"

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc('sp_get_worker_orders', (session['related_id'],))
        orders = cursor.fetchall()
    except Exception as e:
        return f"<h3>工单加载失败！</h3><p>{e}</p><a href='/logout'>返回登录</a>"
    finally:
        cursor.close()
        db.close()

    return render_template('worker_index.html', orders=orders, current_user=session['username'])

# 10. 退出登录
@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

# 11. 业主个人主页
@app.route('/owner_dashboard')
def owner_dashboard():
    if 'username' not in session or session.get('role') != 'owner':
        return "<h3>越权访问！请用业主账号登录。</h3><a href='/login'>返回登录</a>"

    owner_id = session['related_id']  # 当前账号关联的业主编号

    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)

    try:
        # 存储过程只返回近 7 天的通知，过期通知自动隐藏。
        cursor.callproc('sp_get_notices')
        notices = cursor.fetchall()

        cursor.callproc('sp_get_owner_rooms', (owner_id,))
        rooms = cursor.fetchall()

        cursor.callproc('sp_get_owner_repairs', (owner_id,))
        repairs = cursor.fetchall()

        cursor.callproc('sp_get_owner_bills', (owner_id,))
        bills = cursor.fetchall()

        cursor.callproc('sp_get_owner_visitors', (owner_id,))
        visitors = cursor.fetchall()

        cursor.callproc('sp_get_owner_profile', (owner_id,))
        owner_info = cursor.fetchone()
    except Exception as e:
        return f"<h3>业主主页加载失败！</h3><p>{e}</p><a href='/logout'>返回登录</a>"
    finally:
        cursor.close()
        db.close()

    if not owner_info:
        session.clear()
        return redirect(url_for('login'))

    return render_template('owner_index.html',
                           owner=owner_info,
                           rooms=rooms,
                           repairs=repairs,
                           bills=bills,
                           visitors=visitors,
                           notices=notices,
                           current_user=session['username'])


# 业主申请绑定房产
@app.route('/owner_request_room', methods=['GET', 'POST'])
def owner_request_room():
    if 'username' not in session or session.get('role') != 'owner':
        return redirect(url_for('login'))

    if request.method == 'GET':
        return render_template('owner_request_room.html')

    room_id = request.form.get('room_id', '').strip()
    if not room_id:
        flash('请填写要绑定的房号。', 'danger')
        return render_template(
            'owner_request_room.html',
            form=request.form
        )

    owner_id = session['related_id']
    req_id = 'ROOM-' + str(int(datetime.datetime.now().timestamp()))
    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc(
            'sp_owner_request_room',
            (req_id, owner_id, room_id)
        )
        db.commit()
    except Exception as e:
        db.rollback()
        flash(f'房产绑定申请失败：{e}', 'danger')
        return render_template(
            'owner_request_room.html',
            form=request.form,
            error=str(e)
        )
    finally:
        cursor.close()
        db.close()

    flash('房产绑定申请已提交，请等待管理员审核。', 'success')
    return redirect(url_for('owner_dashboard'))


# 业主提交报修
@app.route('/owner_add_repair', methods=['GET', 'POST'])
def owner_add_repair():
    if 'username' not in session or session.get('role') != 'owner':
        return redirect(url_for('login'))

    owner_id = session['related_id']
    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        try:
            rooms = fetch_owner_rooms(cursor, owner_id)
        except Exception as e:
            return f"<h3>房屋信息加载失败！</h3><p>{e}</p><a href='/owner_dashboard'>返回个人中心</a>"

        if request.method == 'POST':
            room_id = request.form.get('room_id', '').strip()
            description = request.form.get('description', '').strip()
            owner_room_ids = {str(room['room_id']) for room in rooms}

            if not room_id or room_id not in owner_room_ids or not description:
                flash('请选择名下房屋并填写报修内容。', 'danger')
                return render_template(
                    'owner_add_repair.html',
                    rooms=rooms,
                    form=request.form
                )

            order_id = 'REP-' + str(int(datetime.datetime.now().timestamp()))
            try:
                cursor.callproc(
                    'sp_owner_add_repair',
                    (order_id, room_id, description)
                )
                db.commit()
            except Exception as e:
                db.rollback()
                flash(f'报修提交失败：{e}', 'danger')
                return render_template(
                    'owner_add_repair.html',
                    rooms=rooms,
                    form=request.form,
                    error=str(e)
                )

            flash('报修申请已提交，物业将尽快处理。', 'success')
            return redirect(url_for('owner_dashboard'))

        return render_template('owner_add_repair.html', rooms=rooms)
    finally:
        cursor.close()
        db.close()


# 业主缴纳账单
@app.route('/owner_pay_bill/<bill_id>')
def owner_pay_bill(bill_id):
    if 'username' not in session or session.get('role') != 'owner':
        return redirect(url_for('login'))

    owner_id = session['related_id']
    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc('sp_get_owner_bills', (owner_id,))
        bills = cursor.fetchall()
        if not any(str(bill.get('bill_id')) == str(bill_id) for bill in bills):
            flash('账单不存在或不属于当前业主。', 'danger')
            return redirect(url_for('owner_dashboard'))

        cursor.callproc('sp_owner_pay_bill', (bill_id,))
        db.commit()
    except Exception as e:
        db.rollback()
        flash(f'缴费失败：{e}', 'danger')
        return redirect(url_for('owner_dashboard'))
    finally:
        cursor.close()
        db.close()

    flash('缴费成功', 'success')
    return redirect(url_for('owner_dashboard'))


# 业主登记访客
@app.route('/owner_add_visitor', methods=['GET', 'POST'])
def owner_add_visitor():
    if 'username' not in session or session.get('role') != 'owner':
        return redirect(url_for('login'))

    owner_id = session['related_id']
    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        try:
            rooms = fetch_owner_rooms(cursor, owner_id)
        except Exception as e:
            return f"<h3>房屋信息加载失败！</h3><p>{e}</p><a href='/owner_dashboard'>返回个人中心</a>"

        if request.method == 'POST':
            visitor_name = request.form.get('visitor_name', '').strip()
            room_id = request.form.get('room_id', '').strip()
            owner_room_ids = {str(room['room_id']) for room in rooms}

            if not visitor_name or not room_id or room_id not in owner_room_ids:
                flash('请填写访客姓名并选择名下房屋。', 'danger')
                return render_template(
                    'owner_add_visitor.html',
                    rooms=rooms,
                    form=request.form
                )

            visitor_id = 'V-' + str(int(datetime.datetime.now().timestamp()))
            try:
                cursor.callproc(
                    'sp_owner_add_visitor',
                    (visitor_id, visitor_name, room_id)
                )
                db.commit()
            except Exception as e:
                db.rollback()
                flash(f'访客登记失败：{e}', 'danger')
                return render_template(
                    'owner_add_visitor.html',
                    rooms=rooms,
                    form=request.form,
                    error=str(e)
                )

            flash('访客登记成功。', 'success')
            return redirect(url_for('owner_dashboard'))

        return render_template('owner_add_visitor.html', rooms=rooms)
    finally:
        cursor.close()
        db.close()


# 业主申请绑定车位
@app.route('/owner_bind_parking', methods=['GET', 'POST'])
def owner_bind_parking():
    if 'username' not in session or session.get('role') != 'owner':
        return redirect(url_for('login'))

    owner_id = session['related_id']
    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        try:
            rooms = fetch_owner_rooms(cursor, owner_id)
            cursor.callproc('sp_get_available_parking')
            available_parkings = cursor.fetchall()
        except Exception as e:
            return f"<h3>房屋或车位信息加载失败！</h3><p>{e}</p><a href='/owner_dashboard'>返回个人中心</a>"

        if request.method == 'POST':
            room_id = request.form.get('room_id', '').strip()
            parking_id = request.form.get('parking_id', '').strip()
            car_plate = request.form.get('car_plate', '').strip()
            owner_room_ids = {str(room['room_id']) for room in rooms}
            available_parking_ids = {
                str(parking['parking_id']) for parking in available_parkings
            }

            if (
                not room_id
                or room_id not in owner_room_ids
                or not parking_id
                or parking_id not in available_parking_ids
                or not car_plate
            ):
                flash('请选择名下房屋、空闲车位并填写车牌号。', 'danger')
                return render_template(
                    'owner_bind_parking.html',
                    rooms=rooms,
                    available_parkings=available_parkings,
                    form=request.form
                )

            req_id = 'REQ-' + str(int(datetime.datetime.now().timestamp()))
            try:
                cursor.callproc(
                    'sp_owner_request_parking',
                    (req_id, owner_id, room_id, parking_id, car_plate)
                )
                db.commit()
            except Exception as e:
                db.rollback()
                flash(f'车位申请失败：{e}', 'danger')
                return render_template(
                    'owner_bind_parking.html',
                    rooms=rooms,
                    available_parkings=available_parkings,
                    form=request.form,
                    error=str(e)
                )

            flash('车位绑定申请已提交，请等待管理员审核。', 'success')
            return redirect(url_for('owner_dashboard'))

        return render_template(
            'owner_bind_parking.html',
            rooms=rooms,
            available_parkings=available_parkings
        )
    finally:
        cursor.close()
        db.close()


# 业主解绑车位
@app.route('/owner_unbind_parking/<parking_id>')
def owner_unbind_parking(parking_id):
    if 'username' not in session or session.get('role') != 'owner':
        return redirect(url_for('login'))

    owner_id = session['related_id']
    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)
    try:
        cursor.callproc(
            'sp_owner_unbind_parking',
            (owner_id, parking_id)
        )
        db.commit()
    except Exception as e:
        db.rollback()
        flash(f'车位解绑失败：{e}', 'danger')
        return redirect(url_for('owner_dashboard'))
    finally:
        cursor.close()
        db.close()

    flash('车位解绑成功，管理员已收到解绑通知。', 'success')
    return redirect(url_for('owner_dashboard'))


# 12. 业主修改个人资料
@app.route('/owner_edit_profile', methods=['GET', 'POST'])
def owner_edit_profile():
    if 'username' not in session or session.get('role') != 'owner':
        return redirect(url_for('login'))

    owner_id = session['related_id']
    db = get_db_connection()
    cursor = db.cursor(pymysql.cursors.DictCursor)

    try:
        cursor.callproc('sp_get_owner_profile', (owner_id,))
        owner_info = cursor.fetchone()
        # 登录账号由已验证的 Session 提供，业主有效性由存储过程确认。
        account_info = {'username': session['username']}

        if not owner_info or not account_info:
            session.clear()
            return redirect(url_for('login'))

        profile = {
            **owner_info,
            'username': account_info['username']
        }

        if request.method == 'POST':
            username = request.form.get('username', '').strip()
            password = request.form.get('password', '')
            owner_name = request.form.get('owner_name', '').strip()
            phone = request.form.get('phone', '').strip()
            gender = request.form.get('gender', '').strip()

            if not username or not owner_name or not phone or gender not in ('男', '女'):
                return render_template(
                    'owner_edit.html',
                    profile=profile,
                    form=request.form,
                    error='请完整填写登录账号、姓名、电话和性别。'
                )

            if len(username) > 50 or len(password) > 100:
                return render_template(
                    'owner_edit.html',
                    profile=profile,
                    form=request.form,
                    error='登录账号或密码长度超出限制。'
                )

            try:
                cursor.callproc(
                    'sp_owner_update_profile',
                    (owner_id, owner_name, phone, gender)
                )
                cursor.callproc(
                    'sp_owner_update_account',
                    (owner_id, username, password)
                )
                db.commit()
            except pymysql.err.IntegrityError as e:
                db.rollback()
                return render_template(
                    'owner_edit.html',
                    profile=profile,
                    form=request.form,
                    error=f'修改失败：手机号或登录账号已被其他用户使用，请更换后重试。系统报错：{e}'
                )
            except Exception as e:
                db.rollback()
                return render_template(
                    'owner_edit.html',
                    profile=profile,
                    form=request.form,
                    error=f'修改失败：数据库更新异常，请稍后重试。系统报错：{e}'
                )

            session['username'] = username
            flash('个人资料修改成功。', 'success')
            return redirect(url_for('owner_dashboard'))

        return render_template('owner_edit.html', profile=profile)
    except Exception as e:
        return f"<h3>个人资料加载失败！</h3><p>{e}</p><a href='/owner_dashboard'>返回个人中心</a>"
    finally:
        cursor.close()
        db.close()


if __name__ == '__main__':
    app.run(debug=True)
