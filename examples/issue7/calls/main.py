import rates as r
from rates import tax as compute_tax
from rates import subtotal
from rates import fee as imported_fee
from rates import audit as record
import pkg.fees
from pkg import fees as charges
from pkg.fees import Rules as Limits
from pkg.fees import service as compute_charge

def normalize(value): return value
def confirm(value): return value
def persist(value): return value
def reserve(value): return value

def prepare_order(value): return normalize(value)
def confirm_order(value): return confirm(value)
def save_order(value): return persist(value)
def reserve_order(value): return reserve(value)
def quote_fee(value): return imported_fee(value)
def quote_tax(value): return compute_tax(value)
def quote_subtotal(value): return subtotal(value)
def log_payment(value): return record(value)
def estimate_tax(value): return r.tax(value)
def estimate_subtotal(value): return r.subtotal(value)

class Checkout:
    def verify(self, value): return value
    @classmethod
    def limit(cls, value): return value
    def verify_order(self, value): return self.verify(value)
    @classmethod
    def check_limit(cls, value): return cls.limit(value)
    @staticmethod
    def from_desk(value): return Checkout.limit(value)

def quote_service(value): return compute_charge(value)
def local_tax_quote(value):
    from rates import tax as local_tax
    return local_tax(value)
def local_audit(value):
    import rates as local_rates
    return local_rates.audit(value)
def package_service(value): return pkg.fees.service(value)
def aliased_module_service(value): return charges.service(value)
def apply_limit(value): return Limits.limit(value)
def estimate_fee(value): return r.fee(value)
def override_tax(value):
    from rates import audit as compute_tax
    return compute_tax(value)
def delegated_tax(compute_tax, value): return compute_tax(value)
def after_checkout(callback, value): return callback(value)
def remote_store(adapter, value): return adapter.store(value)
