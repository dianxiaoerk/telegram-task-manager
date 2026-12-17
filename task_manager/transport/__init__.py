"""Action outcomes shared by offline and live transports."""


class GatewayRejected(RuntimeError):
    """The transport can prove that no action RPC was submitted."""

    def __init__(self, message='动作未提交', *, code='gateway_rejected', status=409):
        super().__init__(message)
        self.message, self.code, self.status = message, code, status
        self.fields = None


class GatewayUncertain(RuntimeError):
    """An action RPC started; its remote outcome is not known. Never retry it."""
