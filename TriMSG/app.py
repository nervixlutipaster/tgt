from flask import Flask, render_template, request, redirect, url_for, jsonify, session
from flask_sqlalchemy import SQLAlchemy
from flask_socketio import SocketIO, emit, join_room, leave_room
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from datetime import datetime
import os, base64, re, uuid

app = Flask(__name__)
app.config['SECRET_KEY'] = 'trianglemessenger_secret_2024'
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///messenger.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['UPLOAD_FOLDER'] = 'static/uploads'
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024

db = SQLAlchemy(app)
socketio = SocketIO(app, cors_allowed_origins="*")
login_manager = LoginManager(app)
login_manager.login_view = 'login'

# ─── Models ───────────────────────────────────────────────────────────────────

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(32), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    display_name = db.Column(db.String(64), nullable=False)
    avatar = db.Column(db.String(256), default='default')
    bio = db.Column(db.String(256), default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    sent_messages = db.relationship('Message', foreign_keys='Message.sender_id', backref='sender', lazy=True)
    received_messages = db.relationship('Message', foreign_keys='Message.receiver_id', backref='receiver', lazy=True)

    def set_password(self, pw): self.password_hash = generate_password_hash(pw)
    def check_password(self, pw): return check_password_hash(self.password_hash, pw)

class Message(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    receiver_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    content = db.Column(db.Text, nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    read = db.Column(db.Boolean, default=False)

@login_manager.user_loader
def load_user(uid): return User.query.get(int(uid))

# ─── Helpers ──────────────────────────────────────────────────────────────────

def room_id(a, b):
    ids = sorted([a, b])
    return f"chat_{ids[0]}_{ids[1]}"

def user_to_dict(u, include_private=False):
    d = {
        'id': u.id,
        'username': u.username,
        'display_name': u.display_name,
        'avatar': u.avatar,
        'bio': u.bio,
    }
    return d

# ─── Auth Routes ──────────────────────────────────────────────────────────────

@app.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('chat'))
    return redirect(url_for('login'))

@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('chat'))
    if request.method == 'POST':
        data = request.get_json()
        username = data.get('username', '').strip().lower()
        display_name = data.get('display_name', '').strip()
        password = data.get('password', '')

        if not re.match(r'^[a-z0-9_]{3,20}$', username):
            return jsonify({'error': 'Ник должен содержать 3-20 символов: латиница, цифры, _'}), 400
        if len(display_name) < 2:
            return jsonify({'error': 'Имя слишком короткое'}), 400
        if len(password) < 6:
            return jsonify({'error': 'Пароль минимум 6 символов'}), 400
        if User.query.filter_by(username=username).first():
            return jsonify({'error': 'Ник уже занят'}), 400

        user = User(username=username, display_name=display_name)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        login_user(user)
        return jsonify({'ok': True})
    return render_template('auth.html', mode='register')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('chat'))
    if request.method == 'POST':
        data = request.get_json()
        username = data.get('username', '').strip().lower()
        password = data.get('password', '')
        user = User.query.filter_by(username=username).first()
        if not user or not user.check_password(password):
            return jsonify({'error': 'Неверный ник или пароль'}), 401
        login_user(user)
        return jsonify({'ok': True})
    return render_template('auth.html', mode='login')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

# ─── Main App ─────────────────────────────────────────────────────────────────

@app.route('/chat')
@login_required
def chat():
    return render_template('chat.html', user=current_user)

# ─── API ──────────────────────────────────────────────────────────────────────

@app.route('/api/search')
@login_required
def search():
    q = request.args.get('q', '').strip().lower()
    if len(q) < 2:
        return jsonify([])
    users = User.query.filter(
        User.username.like(f'%{q}%'),
        User.id != current_user.id
    ).limit(10).all()
    return jsonify([user_to_dict(u) for u in users])

@app.route('/api/conversations')
@login_required
def conversations():
    uid = current_user.id
    # Get all users we have talked with
    subq = db.session.query(
        db.func.max(Message.id).label('max_id')
    ).filter(
        (Message.sender_id == uid) | (Message.receiver_id == uid)
    ).group_by(
        db.case(
            (Message.sender_id == uid, Message.receiver_id),
            else_=Message.sender_id
        )
    ).subquery()

    last_msgs = Message.query.join(subq, Message.id == subq.c.max_id).order_by(Message.timestamp.desc()).all()

    result = []
    for msg in last_msgs:
        other_id = msg.receiver_id if msg.sender_id == uid else msg.sender_id
        other = User.query.get(other_id)
        if not other: continue
        unread = Message.query.filter_by(sender_id=other_id, receiver_id=uid, read=False).count()
        result.append({
            'user': user_to_dict(other),
            'last_message': msg.content,
            'last_time': msg.timestamp.strftime('%H:%M'),
            'unread': unread,
        })
    return jsonify(result)

@app.route('/api/messages/<int:uid>')
@login_required
def get_messages(uid):
    other = User.query.get_or_404(uid)
    me = current_user.id
    msgs = Message.query.filter(
        ((Message.sender_id == me) & (Message.receiver_id == uid)) |
        ((Message.sender_id == uid) & (Message.receiver_id == me))
    ).order_by(Message.timestamp.asc()).all()

    # Mark as read
    Message.query.filter_by(sender_id=uid, receiver_id=me, read=False).update({'read': True})
    db.session.commit()

    return jsonify({
        'user': user_to_dict(other),
        'messages': [{
            'id': m.id,
            'content': m.content,
            'from_me': m.sender_id == me,
            'time': m.timestamp.strftime('%H:%M'),
        } for m in msgs]
    })

@app.route('/api/profile', methods=['GET', 'POST'])
@login_required
def profile():
    if request.method == 'GET':
        return jsonify(user_to_dict(current_user))

    data = request.get_json()
    if 'display_name' in data:
        dn = data['display_name'].strip()
        if len(dn) < 2:
            return jsonify({'error': 'Имя слишком короткое'}), 400
        current_user.display_name = dn
    if 'bio' in data:
        current_user.bio = data['bio'][:256]
    if 'username' in data:
        un = data['username'].strip().lower()
        if not re.match(r'^[a-z0-9_]{3,20}$', un):
            return jsonify({'error': 'Недопустимый ник'}), 400
        if un != current_user.username and User.query.filter_by(username=un).first():
            return jsonify({'error': 'Ник уже занят'}), 400
        current_user.username = un
    db.session.commit()
    return jsonify({'ok': True, 'user': user_to_dict(current_user)})

@app.route('/api/avatar', methods=['POST'])
@login_required
def upload_avatar():
    data = request.get_json()
    img_data = data.get('image', '')
    if not img_data:
        return jsonify({'error': 'Нет изображения'}), 400

    # Save base64 image
    if ',' in img_data:
        img_data = img_data.split(',')[1]

    fname = f"{current_user.id}_{uuid.uuid4().hex[:8]}.png"
    fpath = os.path.join(app.config['UPLOAD_FOLDER'], fname)
    with open(fpath, 'wb') as f:
        f.write(base64.b64decode(img_data))

    current_user.avatar = fname
    db.session.commit()
    return jsonify({'ok': True, 'avatar': fname})

@app.route('/api/me')
@login_required
def me():
    return jsonify(user_to_dict(current_user))

# ─── SocketIO ─────────────────────────────────────────────────────────────────

@socketio.on('join')
def on_join(data):
    uid = data.get('user_id')
    if uid:
        rid = room_id(current_user.id, int(uid))
        join_room(rid)

@socketio.on('send_message')
def on_message(data):
    to_id = data.get('to')
    content = data.get('content', '').strip()
    if not content or not to_id:
        return
    to_user = User.query.get(to_id)
    if not to_user:
        return

    msg = Message(sender_id=current_user.id, receiver_id=to_id, content=content)
    db.session.add(msg)
    db.session.commit()

    rid = room_id(current_user.id, to_id)
    payload = {
        'id': msg.id,
        'content': content,
        'sender_id': current_user.id,
        'receiver_id': to_id,
        'time': msg.timestamp.strftime('%H:%M'),
        'sender': user_to_dict(current_user),
    }
    emit('new_message', payload, room=rid)

if __name__ == '__main__':
    os.makedirs('static/uploads', exist_ok=True)
    with app.app_context():
        db.create_all()
    socketio.run(app, debug=True, host='0.0.0.0', port=5000)
