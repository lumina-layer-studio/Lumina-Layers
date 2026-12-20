"use strict";

const { MAX_SERIAL_BYTES } = require("./serial-worker-client.cjs");

function sanitizeDisplayString(value, maxLen = 128) {
  if (typeof value !== "string") return undefined;
  // Strip ASCII control chars and C1 control chars for safe display.
  const cleaned = value.replace(/[\u0000-\u001f\u007f-\u009f]/g, " ").trim();
  if (!cleaned) return undefined;
  return cleaned.slice(0, maxLen);
}

function classifyWorkerError(command, error) {
  const message = typeof error?.message === "string" ? error.message : "";
  if (command === "open") {
    if (/access denied|resource busy|port is busy|ebusy|eacces|in use|locked/i.test(message)) {
      return "serial_port_busy";
    }
    if (/error code 31|device attached to the system is not functioning/i.test(message)) {
      return "serial_device_not_functioning";
    }
  }
  return `serial_${command}_failed`;
}

/**
 * Install the neutral SerialPort worker loop onto an Electron utilityProcess parentPort.
 * Does NOT filter by VID/PID, does NOT toggle DTR/RTS manually, does NOT parse device protocols.
 */
function installSerialWorker(parentPort, SerialPort) {
  let port = null;
  let closing = false;
  let writeQueue = Promise.resolve();

  const send = (message) => parentPort.postMessage(message);
  const callbackOp = (start) => new Promise((resolve, reject) => {
    start((err) => (err ? reject(err) : resolve()));
  });

  const run = async (message) => {
    const { requestId, command } = message;
    try {
      let value;
      if (command === "list") {
        const rawList = await SerialPort.list();
        value = rawList
          .slice(0, 128)
          .filter((item) => (
            typeof item?.path === "string"
            && item.path.length > 0
            && item.path.length <= 512
            && !item.path.includes("\0")
          ))
          .map((item) => ({
            path: item.path,
            manufacturer: sanitizeDisplayString(item.manufacturer, 96),
            friendlyName: sanitizeDisplayString(item.friendlyName, 128),
            vendorId: sanitizeDisplayString(item.vendorId, 16),
            productId: sanitizeDisplayString(item.productId, 16),
          }));
      } else if (command === "open") {
        if (port || typeof message.path !== "string" || !message.path || message.path.includes("\0")) {
          throw new Error("invalid_open");
        }
        const baudRate = Number.isInteger(message.baudRate) && message.baudRate > 0 ? message.baudRate : 115200;
        const instance = new SerialPort({
          path: message.path,
          baudRate,
          dataBits: 8,
          stopBits: 1,
          parity: "none",
          rtscts: false,
          hupcl: false,
          xon: false,
          xoff: false,
          xany: false,
          autoOpen: false,
          lock: true,
          highWaterMark: MAX_SERIAL_BYTES,
        });
        port = instance;
        closing = false;

        instance.on("data", (chunk) => {
          const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
          for (let offset = 0; offset < buf.length; offset += MAX_SERIAL_BYTES) {
            send({
              type: "data",
              data: new Uint8Array(buf.subarray(offset, offset + MAX_SERIAL_BYTES)),
            });
          }
        });
        instance.on("error", () => {
          if (!closing) send({ type: "error", error: "serial_write_failed" });
        });
        instance.on("close", () => {
          if (port === instance) port = null;
          if (!closing) send({ type: "closed" });
        });

        await callbackOp((cb) => instance.open(cb));
      } else if (command === "write") {
        if (
          !port?.isOpen
          || !(message.bytes instanceof Uint8Array)
          || message.bytes.byteLength === 0
          || message.bytes.byteLength > MAX_SERIAL_BYTES
        ) {
          throw new Error("invalid_write");
        }
        await callbackOp((cb) => port.write(Buffer.from(message.bytes), cb));
        await callbackOp((cb) => port.drain(cb));
      } else if (command === "close") {
        closing = true;
        if (port?.isOpen) {
          await callbackOp((cb) => port.close(cb));
        }
        port = null;
      } else {
        throw new Error("invalid_command");
      }

      send({ requestId, command, ok: true, value });
    } catch (error) {
      if (command === "open") {
        port = null;
      }
      send({ requestId, command, ok: false, error: classifyWorkerError(command, error) });
    }
  };

  parentPort.on("message", (event) => {
    const data = event?.data ?? event;
    if (!data || !Number.isSafeInteger(data.requestId) || typeof data.command !== "string") return;
    if (data.command === "write" || data.command === "close") {
      writeQueue = writeQueue.then(() => run(data));
    } else {
      void run(data);
    }
  });
}

if (process.parentPort) {
  let SerialPort;
  try {
    ({ SerialPort } = require("serialport"));
  } catch {
    process.parentPort.postMessage({ type: "unavailable", error: "serial_binding_missing" });
    SerialPort = null;
  }
  if (SerialPort) {
    try {
      installSerialWorker(process.parentPort, SerialPort);
      process.parentPort.postMessage({
        type: "ready",
        node: process.version,
        napi: process.versions.napi,
        platform: process.platform,
        arch: process.arch,
      });
    } catch {
      process.parentPort.postMessage({ type: "error", error: "serial_worker_failed" });
    }
  }
}

module.exports = { installSerialWorker, sanitizeDisplayString, classifyWorkerError };
