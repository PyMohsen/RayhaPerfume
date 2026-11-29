# Generated manually to match Django 5.2 schema for SnappPay integration

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0009_directpayment'),
    ]

    operations = [
        migrations.AddField(
            model_name='directpayment',
            name='snapppay_payment_token',
            field=models.CharField(blank=True, max_length=500, verbose_name='توکن اسنپ‌پی'),
        ),
        migrations.AddField(
            model_name='directpayment',
            name='snapppay_transaction_id',
            field=models.CharField(blank=True, max_length=100, null=True, unique=True, verbose_name='شناسه تراکنش اسنپ‌پی'),
        ),
        migrations.AddField(
            model_name='order',
            name='snapppay_cart_id',
            field=models.PositiveIntegerField(blank=True, null=True, verbose_name='شناسه سبد اسنپ‌پی'),
        ),
        migrations.AddField(
            model_name='order',
            name='snapppay_payment_token',
            field=models.CharField(blank=True, max_length=500, verbose_name='توکن پرداخت اسنپ‌پی'),
        ),
        migrations.AddField(
            model_name='order',
            name='snapppay_transaction_id',
            field=models.CharField(blank=True, max_length=100, null=True, unique=True, verbose_name='شناسه تراکنش اسنپ‌پی'),
        ),
        migrations.AddField(
            model_name='paymentsession',
            name='snapppay_payment_token',
            field=models.CharField(blank=True, max_length=500, verbose_name='توکن اسنپ‌پی'),
        ),
        migrations.AddField(
            model_name='paymentsession',
            name='snapppay_transaction_id',
            field=models.CharField(blank=True, max_length=100, null=True, unique=True, verbose_name='شناسه تراکنش اسنپ‌پی'),
        ),
        migrations.AlterField(
            model_name='directpayment',
            name='payment_method',
            field=models.CharField(
                choices=[
                    ('sep', 'درگاه بانکی سپ'),
                    ('torobpay', 'ترب‌پی (پرداخت اعتباری)'),
                    ('snapppay', 'اسنپ‌پی (پرداخت ۴ قسطه و اعتباری)'),
                ],
                default='sep',
                max_length=20,
                verbose_name='روش پرداخت',
            ),
        ),
        migrations.AlterField(
            model_name='order',
            name='payment_method',
            field=models.CharField(
                choices=[
                    ('sep', 'درگاه بانکی سپ'),
                    ('torobpay', 'ترب‌پی (پرداخت اعتباری)'),
                    ('snapppay', 'اسنپ‌پی (پرداخت ۴ قسطه و اعتباری)'),
                ],
                default='sep',
                max_length=20,
                verbose_name='روش پرداخت',
            ),
        ),
        migrations.AlterField(
            model_name='paymentsession',
            name='payment_method',
            field=models.CharField(
                choices=[
                    ('sep', 'درگاه بانکی سپ'),
                    ('torobpay', 'ترب‌پی (پرداخت اعتباری)'),
                    ('snapppay', 'اسنپ‌پی (پرداخت ۴ قسطه و اعتباری)'),
                ],
                default='sep',
                max_length=20,
                verbose_name='روش پرداخت',
            ),
        ),
    ]
