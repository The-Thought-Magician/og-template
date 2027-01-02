"""The errors of the container driver. Each message is one plain sentence the owner can act on."""


class ContainerError(Exception):
    """The call failed. `message` is shown to the caller."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ContainerRefused(ContainerError):
    """The call is not allowed here: containers are off, a limit would be passed, or the thing is
    not ours."""


class ContainerTimeout(ContainerError):
    """The call ran past its time limit. The container may still be running, so the caller decides
    what to do."""
