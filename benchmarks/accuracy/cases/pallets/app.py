import flask
from flask import Flask, jsonify
from flask.json import JSONEncoder
from itsdangerous import TimedJSONWebSignatureSerializer, URLSafeTimedSerializer
from jinja2 import Environment, Markup, Template, contextfunction
from markupsafe import escape, soft_unicode
from werkzeug.security import generate_password_hash
from werkzeug.urls import iri_to_uri, url_quote

app = Flask(__name__)


@app.before_first_request
def warm_up():
    pass


@app.route("/")
def index():
    return jsonify(ok=True)


@contextfunction
def current_user(context):
    return context.get("user")


class Encoder(JSONEncoder):
    pass


token = URLSafeTimedSerializer("secret").dumps({"a": 1})
legacy = TimedJSONWebSignatureSerializer("secret", expires_in=60)
page = Template("{{ x }}").render(x=escape("<b>"))
env = Environment(autoescape=True)
safe = Markup("<i>")
text = soft_unicode("x")
quoted = url_quote("a b")
iri = iri_to_uri("http://example.com/\u00e4")
hashed = generate_password_hash("pw")
payload = flask.json.dumps({"a": 1}, app=app)
