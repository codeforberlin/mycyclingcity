# FTMS Simulator (HIL)

Wemos D1 Mini32 as BLE FTMS Indoor Bike peripheral for DEV-LAB.

## Build / flash

```bash
cd mcc-esp32/ftms_simulator
pio run -e ftms_simulator -t upload --upload-port /dev/ttyFTMS_SIM
pio device monitor -b 115200 --port /dev/ttyFTMS_SIM
```

## Hardware

- I2C OLED 128×64: SDA=GPIO21, SCL=GPIO22
- No WiFi; BLE advertising name `MCC-FTMS-SIM`

## Serial CLI

Prefix `[FTMS-SIM]`. Commands: `HELP`, `GET STATUS`, `DEBUG ON|OFF`,
`SET SPEED=25 CADENCE=80 POWER=150`, `SIMULATE RAMP 40 0.5 1000`,
`SET FEATURES=<machine_hex>,<target_hex>`.
