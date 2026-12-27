from flask import Flask, render_template
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_wtf import CSRFProtect
from config import Config
from flask_mail import Mail
from flask_migrate import Migrate

db = SQLAlchemy()
login_manager = LoginManager()
csrf = CSRFProtect()
mail = Mail()
migrate = Migrate()

def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)
    
    @app.template_filter('compact_num')
    def compact_num(value):
        """1234 -> 1.2K, 1250000 -> 1.25M, 500 -> 500"""
        try:
            n = float(value or 0)
        except (TypeError, ValueError):
            return value
        if abs(n) >= 1_000_000_000:
            v = n / 1_000_000_000
            return f"{v:.2f}B".rstrip('0').rstrip('.') + 'B' if v != int(v) else f"{int(v)}B"
        if abs(n) >= 1_000_000:
            v = n / 1_000_000
            s = f"{v:.2f}".rstrip('0').rstrip('.')
            return f"{s}M"
        if abs(n) >= 1_000:
            v = n / 1_000
            s = f"{v:.1f}".rstrip('0').rstrip('.')
            return f"{s}K"
        # No decimals for whole UGX
        return f"{int(n):,}" if n == int(n) else f"{n:,.2f}"

    # Initialize extensions
    db.init_app(app)
    mail.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)
    migrate.init_app(app, db)

    # Flask-Login configuration
    login_manager.login_view = 'auth.login'
    login_manager.login_message_category = 'info'
    
    

    # Register Blueprints
    from app.routes.dashboard import dashboard_bp
    from app.routes.secretary import secretary_bp
    from app.routes.treasurer import treasurer_bp
    from app.routes.finance import finance_bp
    from app.routes.auth import auth_bp
    from app.routes.member import member_bp
    from app.routes.chair import chair_bp
    from app.routes.loans import loans_bp
    
    
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(loans_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(member_bp)
    app.register_blueprint(chair_bp)
    app.register_blueprint(secretary_bp)
    app.register_blueprint(treasurer_bp)
    app.register_blueprint(finance_bp)

    # Main Landing Page Route
    @app.route('/')
    def index():
        return render_template('index.html')

    return app