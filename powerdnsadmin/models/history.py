
from powerdnsadmin.lib.utc import utc_now_naive

from ..lib.client_request import request_host_and_user_agent
from .base import db


class History(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    # format of msg field must not change. History traversing is done using part of the msg field
    msg = db.Column(db.String(256))
    # detail = db.Column(db.Text().with_variant(db.Text(length=2**24-2), 'mysql'))
    detail = db.Column(db.Text())
    created_by = db.Column(db.String(128))
    created_on = db.Column(db.DateTime, index=True, default=utc_now_naive)
    domain_id = db.Column(db.Integer,
                          db.ForeignKey('domain.id', ondelete='SET NULL'),
                          nullable=True)
    host = db.Column(db.String(255), nullable=True)
    user_agent = db.Column(db.String(512), nullable=True)

    def __init__(self, id=None, msg=None, detail=None, created_by=None,
                 domain_id=None, host=None, user_agent=None):
        self.id = id
        self.msg = msg
        self.detail = detail
        self.created_by = created_by
        self.domain_id = domain_id
        self.host = host
        self.user_agent = user_agent

    def __repr__(self):
        return f'<History {self.msg}>'

    def add(self):
        """
        Add an event to history table
        """
        h = History()
        h.msg = self.msg
        h.detail = self.detail
        h.created_by = self.created_by
        h.domain_id = self.domain_id
        host, user_agent = request_host_and_user_agent()
        h.host = self.host or host
        h.user_agent = self.user_agent or user_agent
        db.session.add(h)
        db.session.commit()
