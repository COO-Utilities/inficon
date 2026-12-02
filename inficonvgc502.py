"""
Inficon VGC502 Controller Interface
"""
import sys
import socket
from errno import EISCONN
from typing import Optional, Union

from hardware_device_base import HardwareSensorBase


class InficonVGC502(HardwareSensorBase):
    """Class for interfacing with InficonVGC502"""
    # pylint: disable=too-many-instance-attributes

    UNIT_CODES = ("mbar", "Torr", "Pascal", "Micron", "hPascal", "Volt")

    def __init__(self, log: bool=True, logfile: str =__name__.rsplit('.', 1)[-1],
                 timeout: int=1):
        """Initialize the InficonVGC502 class.
        Args:
            log (bool): If True, start logging.
            logfile (str, optional): Path to log file.
            timeout (int, optional): Timeout in seconds.
        """
        super().__init__(log, logfile)
        self.timeout = timeout
        self.type = ""
        self.model = ""
        self.serial_number = None
        self.firmware_version = ""
        self.hardware_version = ""
        self.pressure_units = ""
        self.n_gauges = 0
        self.sock: socket.socket | None = None

    def connect(self, host, port, con_type="tcp") -> None:  # pylint: disable=W0221
        """ Connect to the controller. """
        if self.validate_connection_params((host, port)):
            if con_type == "tcp":
                if self.sock is None:
                    self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    self.sock.connect((host, port))
                    self.report_info(f"Connected to {host}:{port}")
                    self._set_connected(True)
                    # ensure subsequent ops also use timeout
                    self.sock.settimeout(self.timeout)

                except OSError as e:
                    if e.errno == EISCONN:
                        self.report_info("Already connected")
                        self._set_connected(True)
                    else:
                        self.report_error(f"Connection error: {e.strerror}")
                        self._set_connected(False)
                        raise DeviceConnectionError("Connection failed") from e
                # clear socket
                if self.is_connected():
                    self._clear_socket()
            elif con_type == "serial":
                self.report_error("Serial connection not supported")
            else:
                self.report_error(f"Unknown con_type: {con_type}")
        else:
            self.report_error(f"Invalid connection arguments: {host}:{port}")

    def _clear_socket(self) -> None:
        """Clear the socket connection."""
        if self.sock:
            self.sock.setblocking(False)
            while True:
                try:
                    _ = self.sock.recv(1024)
                except BlockingIOError:
                    break
            self.sock.setblocking(True)

    def disconnect(self) -> None:
        """Close the TCP connection."""
        try:
            self.report_debug("Closing connection to controller")
            if self.sock:
                self.sock.close()
            self._set_connected(False)
            self.report_info("Disconnected from controller")
        except Exception as ex:
            raise IOError(f"Failed to close connection: {ex}") from ex

    def _send_command(self, command: str) -> bool:  # pylint: disable=W0221
        """
        Send a command to the controller.

        :param command: (str) Command to send.
        :return: True on success, False on failure.
        """
        if not self.is_connected():
            self.report_error("Controller not connected")
            return False
        try:
            self.report_debug(f"Sending command: {command}")
            command += "\r\n"
            with self.lock:
                self.sock.sendall(command.encode())
        except Exception as ex:
            self.report_error(f"Failed to send command: {ex}")
            raise IOError(f"Failed to send command: {ex}") from ex
        self.report_debug("Command sent")
        return True

    def _send_enq(self) -> bool:
        """Send ENQ to the controller."""
        try:
            self.report_debug("Sending ENQ to controller")
            with self.lock:
                self.sock.sendall(b"\x05")
        except Exception as ex:
            self.report_error(f"Failed to send ENQ: {ex}")
            raise IOError(f"Failed to send ENQ: {ex}") from ex
        return True

    def _read_until(self, terminator: bytes = b"\r\n", max_bytes: int = 4096) -> bytes:
        """Read until 'terminator' or timeout. Returns bytes including the terminator."""
        buf = bytearray()
        try:
            while True:
                chunk = self.sock.recv(1)
                if not chunk:
                    # peer closed
                    break
                buf += chunk
                if buf.endswith(terminator):
                    break
                if len(buf) >= max_bytes:
                    break
                # self.report_debug("Input buffer: %r", buf)
            return bytes(buf)
        except Exception as ex:
            raise IOError(f"Failed to _read_until: {ex}") from ex

    def _read_reply(self) -> Union[str, None]:
        """Read reply from controller."""
        if not self.is_connected():
            self.report_error("Controller not connected")
        else:
            try:
                ack = self._read_until(b"\r\n").strip()
                self.report_debug(f"Reply received: {ack}")
            except socket.timeout:
                self.report_error("Socket timeout")
                return None

            # ACK received
            if ack == b"\x06":
                self.report_debug("ACK received, sending ENQ")
                try:
                    if self._send_enq():
                        response = self._read_until(b"\r\n").decode().strip()
                    else:
                        self.report_error("Error sending ENQ")
                        return None
                except socket.timeout:
                    self.report_error("Socket timeout")
                    return None
                except OSError as e:
                    self.report_error(f"IO error while receiving response: {e}")
                    return None

                self.report_debug(f"Response received: {response}")
                return response

            if ack == b'\x15':
                self.report_warning("NAK received, try command again.")
            else:
                self.report_error("ACK NOT received")
        return None

    def initialize(self) -> bool:
        """Initialize the controller."""
        self.report_debug("Initializing controller")
        if self._send_command("UNI"):
            unit_code = self._parse_unit_code(self._read_reply())
            if unit_code is not None:
                self.pressure_units = self.UNIT_CODES[unit_code]
        if self._send_command("AYT"):
            dev_info = self._read_reply()
            dev_items = dev_info.split(",") if dev_info is not None else []
            if len(dev_items) == 5:
                self.type = dev_items[0]
                self.model = dev_items[1]
                self.firmware_version = dev_items[3]
                self.hardware_version = dev_items[4]
                try:
                    self.serial_number = int(dev_items[2])
                except ValueError:
                    self.report_error(f"Invalid serial number: {dev_items[2]}")
                    self.serial_number = None
                try:
                    self.n_gauges = int(self.type[-1])
                    self.initialized = True
                except (ValueError, IndexError):
                    self.report_error(f"Invalid gauge type, unable to parse n_gauges: {self.type}")
                    self.n_gauges = 0
            else:
                self.report_error(f"Error initializing controller: {dev_info}")
        else:
            self.report_error("Failed to initialize controller")
        return self.initialized

    def set_pressure_unit(self, unit_code: int =1) -> bool:
        """ Set the pressure units
        :param unit_code: (int) Pressure unit code
        :return: True on success, False on failure.

        Codes: 0 - mbar, 1 - Torr, 2 - Pascal, 3 - Micron, 4 - hPascal, 5 - Volt
        """
        retval = False
        if unit_code < 0 or unit_code > 5:
            self.report_error(f"Unit code not between 0 and 5 inclusive: {unit_code}")
        else:
            if self._send_command(f"UNI,{unit_code}"):
                received = self._parse_unit_code(self._read_reply())
                if received is not None:
                    self.pressure_units = self.UNIT_CODES[received]
                    if received != unit_code:
                        self.report_error(
                            f"Requested pressure unit code not achieved: {received}")
                    else:
                        retval = True
        return retval

    def get_pressure_unit(self) -> Optional[int]:
        """ Get the pressure unit code.

        :return: Unit code 0-5, or None if the device did not return a valid code.
        """
        if self._send_command("UNI"):
            received = self._parse_unit_code(self._read_reply())
            if received is not None:
                self.pressure_units = self.UNIT_CODES[received]
        else:
            received = None
        return received

    def _parse_unit_code(self, reply: Optional[str]) -> Optional[int]:
        """Parse a pressure unit code reply.

        :param reply: Raw reply from _read_reply (may be None).
        :return: Unit code 0-5, or None if the reply is missing or invalid.
        """
        if reply is None:
            self.report_error("No reply received for pressure unit query")
            return None
        try:
            code = int(reply)
        except (TypeError, ValueError):
            self.report_error(f"Invalid pressure unit reply: {reply!r}")
            return None
        if not 0 <= code < len(self.UNIT_CODES):
            self.report_error(f"Invalid pressure unit received: {code}")
            return None
        return code

    def read_temperature(self) -> float:
        """ Read temperature from controller in degrees Celsius."""
        command = "TMP"
        try:
            self._send_command(command)
        except DeviceConnectionError:
            self.report_error(f"Connection error: {command}")
            raise
        except OSError as e:
            self.report_error(f"Failed to send command: {e}")
            raise DeviceConnectionError("Write failed") from e

        response = self._read_reply()
        self.report_debug(f"Temperature response: {response}")
        try:
            value = float(response)
            return value
        except ValueError as e:
            self.report_error(f"Failed to parse response: {e}")
            return sys.float_info.max

    def read_pressure(self, gauge: int = 1) -> float:
        """Read pressure from gauge 1 to n.
        Returns float, or sys.float_info.max on timeout/parse error."""
        # pylint: disable=too-many-branches
        if not self.is_initialized():
            self.initialize()
        if not isinstance(gauge, int) or gauge < 1 or gauge > self.n_gauges:
            self.report_error(f"gauge number must be between 1 and {self.n_gauges}, inclusive")
            return sys.float_info.max

        # Command format: PR{gauge}
        command = f"PR{gauge}"
        try:
            self._send_command(command)
        except DeviceConnectionError:
            self.report_error(f"Connection error: {command}")
            raise
        except OSError as e:
            self.report_error(f"Failed to send command: {e}")
            raise DeviceConnectionError("Write failed") from e

        # Read acknowledgment line (controller typically replies with ACK/NAK ending CRLF)
        response = self._read_reply()
        self.report_debug(f"Pressure response: {response}")

        # Expected like: "PR1,<value>"
        try:
            parts = response.split(",")
            value = float(parts[1])
            return value
        except (IndexError, ValueError, AttributeError) as e:
            self.report_error(f"Failed to parse response: {e}")
            return sys.float_info.max

    def get_atomic_value(self, item: str ="") -> float:
        """
            Read the latest value of a specific channel.

            Args:
                item (str): Channel name (e.g., "pressure1")

            Returns:
                float: Current value, or NaN if invalid.
        """
        if "pressure" in item:
            try:
                gauge_num = int(item.split("pressure")[-1])
                value = self.read_pressure(gauge=gauge_num)
            except ValueError:
                self.report_error(f"Invalid item: {item}")
                value = sys.float_info.max
        elif "temperature" in item:
            value = float(self.read_temperature())
        elif "units" in item:
            self.get_pressure_unit()
            value = self.pressure_units
        else:
            self.report_error(f"Unknown item: {item}")
            value = sys.float_info.max
        return value

    def run_manually(self):
        """Input commands manually."""
        while True:
            cmd = input("> ")
            if not cmd:
                break

            if self._send_command(cmd):
                ret = self._read_reply()
                print(ret)

        print("End.")

class WrongCommandError(Exception):
    """Exception raised when a wrong command is sent."""


class UnknownResponse(Exception):
    """Exception raised when an unknown response is received."""


class DeviceConnectionError(Exception):
    """Exception raised when a device connection error occurs."""
