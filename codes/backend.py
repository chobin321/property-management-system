from flask import Flask, render_template, request, redirect, url_for, session
import pymysql
import datetime

app = Flask(__name__)
# 用于加密 session 的密钥，随便写
app.secret_key = 'property_management_system_2026'

def get_db_connection():
    return pymysql.connect(
        host='127.0.0.1', 
        user='root', 
        password='你的root密码',  # ⚠️ 务必改成你自己的密码！
        database='propertydb', 
        charset='utf8mb4'
    )

# 1. 登录页面
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']

        db = get_db_connection()
        cursor = db.cursor()
        sql = "SELECT role, related_id FROM User_Account WHERE username=%s AND password=%s"
        cursor.execute(sql, (username, password))
        user = cursor.fetchone()
        cursor.close()
        db.close()

        if user:
            session['username'] = username
            session['role'] = user[0]
            session['related_id'] = user[1]
            return redirect(url_for('index'))
        else:
            return render_template('login.html', error='账号或密码错误，请重试！')

    return render_template('login.html')

# 2. 首页（业主列表）
@app.route('/')
def index():
    if 'username' not in session:
        return redirect(url_for('login'))

    db = get_db_connection()
    cursor = db.cursor()
    cursor.execute("SELECT owner_id, owner_name, phone, gender FROM Owner")
    owners = cursor.fetchall()
    cursor.close()
    db.close()
    
    return render_template('index.html', owners=owners, current_user=session['username'])

# 3. 新增业主
@app.route('/add_owner', methods=['GET', 'POST'])
def add_owner():
    if 'username' not in session:
        return redirect(url_for('login'))
        
    if request.method == 'POST':
        owner_name = request.form['owner_name']
        phone = request.form['phone']
        gender = request.form['gender']
        
        # 模拟生成 U-时间戳 的 ID
        owner_id = 'U-' + str(int(datetime.datetime.now().timestamp()))
        
        db = get_db_connection()
        cursor = db.cursor()
        try:
            sql = "INSERT INTO Owner (owner_id, owner_name, phone, gender) VALUES (%s, %s, %s, %s)"
            cursor.execute(sql, (owner_id, owner_name, phone, gender))
            db.commit()
        except Exception as e:
            db.rollback()
            return f"<h3>添加失败！可能是手机号重复。</h3><p>{e}</p><a href='/add_owner'>返回</a>"
        finally:
            cursor.close()
            db.close()
            
        return redirect(url_for('index'))
        
    return render_template('add_owner.html')

# 4. 退出登录
@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

if __name__ == '__main__':
    app.run(debug=True)