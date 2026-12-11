# Generated manually for Phase 0.2 (PaymentResultGrant).

import django.db.models.deletion
from django.db import migrations, models

import apps.orders.models


class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0010_order_snapppay_fields'),
    ]

    operations = [
        migrations.CreateModel(
            name='PaymentResultGrant',
            fields=[
                (
                    'id',
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name='ID',
                    ),
                ),
                (
                    'token',
                    models.CharField(
                        default=apps.orders.models.generate_payment_result_grant_token,
                        editable=False,
                        max_length=64,
                        unique=True,
                        verbose_name='توکن دسترسی',
                    ),
                ),
                (
                    'created_at',
                    models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد'),
                ),
                (
                    'expires_at',
                    models.DateTimeField(
                        db_index=True,
                        default=apps.orders.models.payment_result_grant_expiry,
                        verbose_name='تاریخ انقضا',
                    ),
                ),
                (
                    'revoked_at',
                    models.DateTimeField(blank=True, null=True, verbose_name='زمان ابطال'),
                ),
                (
                    'direct_payment',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='result_grants',
                        to='orders.directpayment',
                        verbose_name='پرداخت مستقیم',
                    ),
                ),
                (
                    'session',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='result_grants',
                        to='orders.paymentsession',
                        verbose_name='جلسه پرداخت',
                    ),
                ),
            ],
            options={
                'verbose_name': 'مجوز نمایش نتیجه پرداخت',
                'verbose_name_plural': 'مجوزهای نمایش نتیجه پرداخت',
                'ordering': ['-created_at'],
            },
        ),
        migrations.AddConstraint(
            model_name='paymentresultgrant',
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(session__isnull=False, direct_payment__isnull=True)
                    | models.Q(session__isnull=True, direct_payment__isnull=False)
                ),
                name='prg_one_target',
            ),
        ),
        migrations.AddIndex(
            model_name='paymentresultgrant',
            index=models.Index(
                fields=['session', 'expires_at'],
                name='prg_session_exp_idx',
            ),
        ),
        migrations.AddIndex(
            model_name='paymentresultgrant',
            index=models.Index(
                fields=['direct_payment', 'expires_at'],
                name='prg_direct_exp_idx',
            ),
        ),
    ]
