from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy

from contracts.team import Base

db = SQLAlchemy(model_class=Base)


migrate = Migrate(render_as_batch=False)
