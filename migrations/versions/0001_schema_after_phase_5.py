"""Schema after phase 5 (existing SQLite databases are stamped with this revision).

Revision ID: 0001
Revises: 
Create Date: 2026-12-25 09:42:12.128310
"""
from alembic import op
import sqlalchemy as sa


revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('call_consents',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('phone', sa.Text(), nullable=False),
    sa.Column('consent_status', sa.Text(), server_default=sa.text("'unknown'"), nullable=False),
    sa.Column('consent_scope', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('consent_source', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.Column('consent_recorded_at', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.Column('opted_out_at', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('phone')
    )
    op.create_table('conversations',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('session_id', sa.Text(), nullable=False),
    sa.Column('role', sa.Text(), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.CheckConstraint("role IN ('user','assistant')", name='ck_conversations_role'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('conversations', schema=None) as batch_op:
        batch_op.create_index('idx_conversations_session', ['session_id', 'id'], unique=False)

    op.create_table('events',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('kind', sa.Text(), server_default=sa.text("'turn'"), nullable=False),
    sa.Column('session_id', sa.Text(), nullable=False),
    sa.Column('channel', sa.Text(), server_default=sa.text("'web'"), nullable=False),
    sa.Column('language', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('mode', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('topic', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('message', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('reply', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('tools', sa.Text(), server_default=sa.text("'[]'"), nullable=False),
    sa.Column('product_ids', sa.Text(), server_default=sa.text("'[]'"), nullable=False),
    sa.Column('unmatched_search', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('cart_changed', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('response_ms', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('error', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.CheckConstraint("kind IN ('turn','cart_add')", name='ck_events_kind'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('events', schema=None) as batch_op:
        batch_op.create_index('idx_events_session', ['session_id', 'id'], unique=False)
        batch_op.create_index('idx_events_time', ['created_at'], unique=False)

    op.create_table('offers',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('title', sa.Text(), nullable=False),
    sa.Column('description', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('discount_type', sa.Text(), server_default=sa.text("'percentage'"), nullable=False),
    sa.Column('discount_value', sa.Float(), server_default=sa.text('0'), nullable=False),
    sa.Column('coupon_code', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.Column('applicable_categories', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.Column('starts_at', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.Column('ends_at', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.Column('terms', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.Column('active', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('payment_events',
    sa.Column('event_id', sa.Text(), nullable=False),
    sa.Column('event', sa.Text(), nullable=False),
    sa.Column('received_at', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('event_id')
    )
    op.create_table('products',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('category', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.Column('color', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.Column('size', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.Column('price', sa.Float(), server_default=sa.text('0'), nullable=False),
    sa.Column('stock', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('description', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.Column('image_url', sa.Text(), server_default=sa.text("('')"), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('whatsapp_contacts',
    sa.Column('phone', sa.Text(), nullable=False),
    sa.Column('profile_name', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('last_inbound_at', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('opted_out', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('updated_at', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('phone')
    )
    op.create_table('whatsapp_inbound',
    sa.Column('message_sid', sa.Text(), nullable=False),
    sa.Column('phone', sa.Text(), nullable=False),
    sa.Column('received_at', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('message_sid')
    )
    op.create_table('back_in_stock_requests',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('product_id', sa.Integer(), nullable=False),
    sa.Column('phone', sa.Text(), nullable=False),
    sa.Column('status', sa.Text(), server_default=sa.text("'waiting'"), nullable=False),
    sa.Column('channel', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('error', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('notified_at', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('product_id', 'phone', 'status', name='uq_back_in_stock')
    )
    op.create_table('cart_items',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('session_id', sa.Text(), nullable=False),
    sa.Column('product_id', sa.Integer(), nullable=False),
    sa.Column('quantity', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.Column('size', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.CheckConstraint('quantity > 0', name='ck_cart_items_quantity'),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('session_id', 'product_id', 'size', name='uq_cart_items_line')
    )
    op.create_table('conversation_reviews',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('session_id', sa.Text(), nullable=False),
    sa.Column('event_id', sa.Integer(), nullable=True),
    sa.Column('note', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('status', sa.Text(), server_default=sa.text("'open'"), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.Text(), nullable=False),
    sa.CheckConstraint("status IN ('open','resolved')", name='ck_reviews_status'),
    sa.ForeignKeyConstraint(['event_id'], ['events.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('low_stock_alerts',
    sa.Column('product_id', sa.Integer(), nullable=False),
    sa.Column('stock', sa.Integer(), nullable=False),
    sa.Column('alerted_at', sa.Text(), nullable=False),
    sa.Column('status', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('error', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('product_id')
    )
    op.create_table('orders',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('order_number', sa.Text(), nullable=False),
    sa.Column('session_id', sa.Text(), nullable=False),
    sa.Column('customer_name', sa.Text(), nullable=False),
    sa.Column('phone', sa.Text(), nullable=False),
    sa.Column('address', sa.Text(), nullable=False),
    sa.Column('total', sa.Float(), nullable=False),
    sa.Column('status', sa.Text(), server_default=sa.text("'Received'"), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('payment_method', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('payment_status', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('payment_expires_at', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('stock_held', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.Column('notify_opt_in', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('order_number')
    )
    op.create_table('wishlist_items',
    sa.Column('session_id', sa.Text(), nullable=False),
    sa.Column('product_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('session_id', 'product_id', name='pk_wishlist_items')
    )
    op.create_table('notifications',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('order_id', sa.Integer(), nullable=False),
    sa.Column('event', sa.Text(), nullable=False),
    sa.Column('channel', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('recipient', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('body', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('status', sa.Text(), server_default=sa.text("'pending'"), nullable=False),
    sa.Column('provider_id', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('error', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.Text(), nullable=False),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('order_id', 'event', name='uq_notifications_order_event')
    )
    op.create_table('order_items',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('order_id', sa.Integer(), nullable=False),
    sa.Column('product_id', sa.Integer(), nullable=True),
    sa.Column('product_name', sa.Text(), nullable=False),
    sa.Column('unit_price', sa.Float(), nullable=False),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.Column('size', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('payments',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('order_id', sa.Integer(), nullable=False),
    sa.Column('gateway', sa.Text(), nullable=False),
    sa.Column('gateway_order_id', sa.Text(), nullable=False),
    sa.Column('gateway_payment_id', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('amount_paise', sa.Integer(), nullable=False),
    sa.Column('currency', sa.Text(), server_default=sa.text("'INR'"), nullable=False),
    sa.Column('status', sa.Text(), server_default=sa.text("'created'"), nullable=False),
    sa.Column('failure_reason', sa.Text(), server_default=sa.text("('')"), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.Text(), nullable=False),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('gateway_order_id')
    )


def downgrade():
    op.drop_table('payments')
    op.drop_table('order_items')
    op.drop_table('notifications')
    op.drop_table('wishlist_items')
    op.drop_table('orders')
    op.drop_table('low_stock_alerts')
    op.drop_table('conversation_reviews')
    op.drop_table('cart_items')
    op.drop_table('back_in_stock_requests')
    op.drop_table('whatsapp_inbound')
    op.drop_table('whatsapp_contacts')
    op.drop_table('products')
    op.drop_table('payment_events')
    op.drop_table('offers')
    with op.batch_alter_table('events', schema=None) as batch_op:
        batch_op.drop_index('idx_events_time')
        batch_op.drop_index('idx_events_session')

    op.drop_table('events')
    with op.batch_alter_table('conversations', schema=None) as batch_op:
        batch_op.drop_index('idx_conversations_session')

    op.drop_table('conversations')
    op.drop_table('call_consents')
