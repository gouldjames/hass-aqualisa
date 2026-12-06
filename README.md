# Aqualisa Smart Shower for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![GitHub Release](https://img.shields.io/github/v/release/gouldjames/hass-aqualisa)](https://github.com/gouldjames/hass-aqualisa/releases)
[![Validate](https://github.com/gouldjames/hass-aqualisa/actions/workflows/validate.yml/badge.svg)](https://github.com/gouldjames/hass-aqualisa/actions/workflows/validate.yml)

A Home Assistant custom integration for [Aqualisa](https://www.aqualisa.co.uk/) digital smart showers. Control your shower and receive real-time status updates via Firebase Cloud Messaging push notifications, with a slow REST poll as a safety net.

## Supported Devices

Any Aqualisa smart shower that works with the official Aqualisa app, including:

- Aqualisa Quartz
- Aqualisa Q
- Aqualisa Optic Q

## Features

### Entities

| Platform | Entity | Description |
|----------|--------|-------------|
| **Switch** | Shower | Simple on/off control, using the same settings as the water heater |
| **Water Heater** | Shower | Full control with target temperature (15–55 °C) and operation mode |
| **Sensor** | Live Temperature | Current water temperature (°C) |
| **Sensor** | Target Temperature | Requested temperature (°C) |
| **Sensor** | Flow Rate | Current flow rate (Min/Med/Max) |
| **Sensor** | Running Time | Elapsed running time (seconds) |
| **Sensor** | Temperature State | Warming / Cooling / At Temperature |
| **Binary Sensor** | Online | Shower connectivity status |
| **Binary Sensor** | Running | Whether the shower is currently running |
| **Select** | Flow Rate | Choose flow rate: Min, Med, or Max |
| **Select** | Outlet | Choose outlet (if multiple outlets are configured) |
| **Number** | Max Duration | Maximum shower duration (60–3600 seconds), kept across restarts |

The switch and the water heater start the shower with the flow, outlet, temperature and duration that the selects, the water heater and the number show. Those follow the shower: after someone showers at Min on the handset from the panel, they show Min and Handset, and the next start from Home Assistant uses them. Changing one while the shower runs changes the running shower straight away.

### Real-Time Updates

This integration uses **Firebase Cloud Messaging (FCM)** to receive push notifications directly from the Aqualisa cloud. Entity states update instantly when the shower is operated from any source — the physical controls, the Aqualisa app, or Home Assistant itself.

Push is the primary path, but the integration also refreshes over REST every 5 minutes. That way a push connection that stops delivering degrades to slow updates rather than leaving every entity frozen at its last known value. Entities are also seeded from the API on startup, so they show real values immediately instead of `unknown` until the shower is next used.

### Multi-Factor Authentication

The config flow supports Aqualisa accounts with MFA enabled (SMS or Email verification).

## Installation

### HACS (Recommended)

1. Open HACS in Home Assistant
2. Click the three dots in the top right and select **Custom repositories**
3. Add `https://github.com/gouldjames/hass-aqualisa` with category **Integration**
4. Search for "Aqualisa" and install
5. Restart Home Assistant

### Manual

1. Copy the `custom_components/aqualisa` folder to your Home Assistant `config/custom_components/` directory
2. Restart Home Assistant

## Configuration

1. Go to **Settings** > **Devices & Services** > **Add Integration**
2. Search for **Aqualisa Smart Shower**
3. Enter your Aqualisa account email and password
4. Select your region (UK or EU)
5. If MFA is enabled, choose your verification method and enter the code

### Signing out

**Settings** > **Devices & Services** > **Aqualisa** > **Configure** signs out: the stored password and session are forgotten, and Home Assistant asks for the password again when you want to reconnect. The entities and their history stay as they are. Deleting the integration signs out too, but takes the entities with it.

## Automation Examples

### Turn on the shower at a scheduled time

```yaml
automation:
  - alias: "Morning shower"
    trigger:
      - platform: time
        at: "06:30:00"
    action:
      - service: switch.turn_on
        target:
          entity_id: switch.aqualisa_shower_shower
```

### Notify when the shower reaches target temperature

```yaml
automation:
  - alias: "Shower ready notification"
    trigger:
      - platform: state
        entity_id: sensor.aqualisa_shower_temperature_state
        to: "At Temperature"
    action:
      - service: notify.mobile_app
        data:
          message: "Your shower is ready!"
```

### Auto-off safety timer

```yaml
automation:
  - alias: "Shower auto-off after 15 minutes"
    trigger:
      - platform: state
        entity_id: binary_sensor.aqualisa_shower_running
        to: "on"
        for:
          minutes: 15
    action:
      - service: switch.turn_off
        target:
          entity_id: switch.aqualisa_shower_shower
```

## Translations

The integration UI is available in:
English, Traditional Chinese (繁體中文), Japanese (日本語), French, German, Spanish, Italian, and Portuguese.

## Troubleshooting

### Live status not updating
The integration registers as an FCM receiver with the Aqualisa cloud. If live updates stop working, try reloading the integration from **Settings** > **Devices & Services** > **Aqualisa** > **Reload**. Entities keep updating on the 5 minute REST poll in the meantime, so a push outage slows updates down rather than stopping them.

To see what the push path is doing, enable debug logging:

```yaml
logger:
  logs:
    custom_components.aqualisa: debug
    firebase_messaging: debug
```

`FCM update for shower` (at debug level) means a push arrived and was applied. `Skipping undecryptable push message` means a message could not be decrypted; it is acked and dropped rather than being allowed to take the connection down with it.

### Network errors
Every request times out after 15 seconds. Reads are retried twice; commands that start, stop or change the shower are never retried, so a command can't reach the shower minutes after you sent it. A failed command shows as an error in Home Assistant instead.

If Aqualisa can't be reached when Home Assistant starts, setup is retried automatically with a growing delay. While Aqualisa is unreachable, the entities show as unavailable.

### Token expiry
When the session expires, the integration refreshes it, and signs in again with the stored password if that fails. If Aqualisa rejects the password, the integration stops trying (so it can't lock your account) and Home Assistant asks you to re-authenticate.

Accounts with MFA can't sign in without a code, so their password isn't stored; Home Assistant asks you to re-authenticate when the session can no longer be refreshed.

## License

MIT

## Disclaimer

This integration is not affiliated with or endorsed by Aqualisa. Use at your own risk.
