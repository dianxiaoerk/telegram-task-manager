"""Compatibility import for callers using the original V3 QR module path."""

from .accounts.qr import QrManager

__all__ = ['QrManager']
