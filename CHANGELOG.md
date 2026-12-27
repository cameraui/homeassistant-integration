# Changelog

## 0.6.3

- **Corrected German texts.** The setup, the options and the PTZ service had spelling mistakes and two different articles for the token.

## 0.6.2

- **The camera.ui update goes away once camera.ui runs the new version.** After an update from the camera.ui interface, Home Assistant kept offering the same version for a while, and installing it again showed a failed update in camera.ui.

## 0.6.1

**Needs camera.ui 2.6.1.** With an older camera.ui the integration keeps working as before.

- **Motion, person, vehicle and animal sensors follow the picture.** Motion is on while camera.ui detects motion, an object sensor while camera.ui tracks that object, not until the whole detection ends. See [Motion and object detection](https://docs.cameraui.com/home-assistant/integration#motion-and-object-detection).
- **The PTZ service moves the PTZ the camera uses.** A camera with more than one PTZ sensor, its own and one from ONVIF say, moves with the one picked in camera.ui. The PTZ attributes of the camera entity come from that sensor too.
- **No more leftover entities.** The update entity of a plugin you uninstall in camera.ui goes away with it, also when the plugin was removed while Home Assistant was off. The Package sensors cameras used to have are removed too.
- **Ready for Home Assistant 2026.12.** The integration no longer writes a deprecation warning about device info to the Home Assistant log, and keeps working past Home Assistant 2027.12.

## 0.6.0

**Needs camera.ui 2.6.0.** With an older camera.ui the integration keeps working, without most of what is new.

- **Home Assistant users without admin rights can open the camera.ui panel.** Set **Cards and panel** to all users and store a viewer token in the integration options. They are signed in as the camera.ui user of that token. See [Sidebar panel](https://docs.cameraui.com/home-assistant/integration#sidebar-panel).
- **New cameras and sensors go into the area of their room.** A device Home Assistant creates from now on goes into the area named like its room in camera.ui, devices already there keep their area.
- **Sensors of one device show up as one device in Home Assistant.** A multi-sensor with contact, temperature and leak becomes one device with its manufacturer, model and firmware, and its entities are named after their part of the device. Entities keep their history.
- **Privacy mode as a switch.** With an admin token each camera gets a Privacy mode switch. While it is on, the camera shows the privacy picture and offers no stream.
- **Assistant cost and tokens as sensors.** With an admin token the camera.ui device shows how many tokens the assistant used this month and what they cost by camera.ui's estimate. See [Assistant usage](https://docs.cameraui.com/home-assistant/integration#assistant-usage).
- **A camera disabled in camera.ui offers no stream.** Before, Home Assistant kept trying to open it.
- **Alarm panels offer only the modes the alarm system has.** A system without night mode, say, shows no night button.
- **Buttons, access readers, chimes, displays and air quality.** Button presses and access attempts arrive as event entities, a display as a text entity, a chime as a siren, and each air quality reading as a sensor of its own. Volume, tone and display presets are under Configuration on the device page.
- **Lights with color temperature or color, and outlets.** A light offers the white tones and colors it has, an outlet shows as an outlet switch.
- **Covers and thermostats.** A blind, shutter or other cover opens and closes, and stops, moves to a position or tilts when it can. A thermostat is a climate entity with its modes, target temperature and humidity, presets and fan modes.
- **Fans, valves and scenes.** A fan sets its speed, direction and oscillation when it can, its presets are a select. A valve opens and closes or moves to a position, and a scene runs from Home Assistant.
- **Humidifiers and dehumidifiers.** A humidifier or dehumidifier sets its target humidity and mode, and shows the humidity it measures and whether it is working when it reports them.
- **Air purifiers and water heaters.** An air purifier is a fan with its speed, presets, automatic mode and child lock, and shows when its filter needs a change. A water heater sets its target temperature and mode, its away mode is a switch.
- **Robot vacuums and lawn mowers.** A vacuum starts, pauses, stops, cleans a spot, returns to its dock, beeps so you can find it and sets its fan speed. A lawn mower starts, pauses and returns to its dock. Each offers only the commands the device has.
- **Media players.** A TV, speaker, receiver or projector turns on and off, plays, pauses, stops and skips, sets its volume or turns it up and down, mutes and switches its input, and shows the title and artist of what plays. It offers only what the device has.
- **A sensor is unavailable while its device is offline.** A camera's own sensor also while its camera is offline. Before, it stayed in place with its last state and a command went nowhere.
- **A lock shows when it is locking, unlocking or jammed.** A lock that can't tell its state shows as unknown instead of unlocked.

## 0.5.4

- **Security fix for the camera.ui panel in the sidebar.**

## 0.5.3

- **Cameras with `/`, `#`, `?` or `%` in their name work in Home Assistant.** The camera entity showed no picture and no live view. In the camera.ui panel and the dashboard cards they open with camera.ui 2.4.7.

## 0.5.2

- **Downloads in the camera.ui panel work again.** Clip exports and backups failed with error 405 inside Home Assistant.

## 0.5.1

- **The camera.ui panel stays on the page you were on when it reloads.** A reload, pull to refresh in the Home Assistant app or the next app start went back to the last camera opened from a notification. Needs camera.ui 2.4.1.
- **The Home Assistant iOS app no longer reopens the camera.ui panel on a camera that can't be found.** It happened on the next app start after you opened a camera.ui notification.

## 0.5.0

**Needs Home Assistant 2026.3 or newer.** Update Home Assistant first, HACS does not offer this version to older installations.

- **The media browser lists every recording of a day.** A day that started during a running event stopped after the first page and listed that event twice. Needs NVR 1.5.1.
- **Detections no longer stay on after the connection to camera.ui drops.** Motion and object sensors turn off and `cameraui_event` fires `end`, so automations waiting for it no longer hang. With camera.ui 2.4.0, detections that are still running stay on and only those that ended during the outage end.
- **Two camera.ui servers in one Home Assistant no longer mix up their entities.** Connection changes and new sensors of one server reached the entities of the other.
- **Reloading or disabling the integration finishes promptly.** It no longer leaves a connection to camera.ui running, and an unreachable server no longer holds the reload for half a minute.
- **The media browser and the dashboard cards give up sooner on an unreachable camera.ui.** Cards fall back to their local copy instead of waiting five minutes.
- **Live view in Home Assistant reacts correctly when camera.ui refuses or drops the stream**, instead of treating every end as a normal close.
- **The integration token stays out of the Home Assistant log.**
- **Clips in the media browser start sooner.** A clip that is already exported or exporting plays without asking camera.ui again, seeking no longer looks up the whole day each time, and thumbnails load only the picture they show.
- **Several people can watch the same clip.** Seeking in one no longer stops the export for everyone, and a clip being exported no longer sits in Home Assistant's memory.
- **On days with more than 600 events, the older clips play too.**
- **Live video through Home Assistant needs less CPU.**
- **The camera.ui panel and the dashboard cards load faster on slow connections.** Replies from camera.ui reach the browser compressed. Needs camera.ui 2.4.0.
- **A server update that camera.ui refuses shows the reason**, for example a worker that would no longer connect to the new version, instead of only an error code.
- **Home Assistant 2026.9 and newer no longer log warnings about the integration.** They asked for a bug report about device handling that stops working in Home Assistant 2027.8.

## 0.4.3

- Dependency updates.

## 0.4.2

- **Update entities follow the server right away.** A plugin or server updated from the camera.ui interface no longer stays listed as pending in Home Assistant for hours, and the install button no longer reinstalls the version that is already running. The server pushes the change over the event socket, the poll behind it runs hourly instead of every six hours.

## 0.4.1

- **Backup before a server update.** The install dialog of the server update entity offers "Create backup before updating"; the backup lands in the camera.ui scheduled-backup folder and a failed backup stops the update. The release notes now say that the update replaces the camera.ui server itself, not just the integration.
- **Updates from Home Assistant can be turned off.** A new option in the integration settings keeps the update entities visible without an install button.
- **The panel's own top bar is gone.** The Home Assistant menu button moves into the camera.ui app: top left on phones, and a "Home Assistant" entry at the bottom of the camera.ui sidebar on desktop when the Home Assistant sidebar is hidden. Needs camera.ui 2.1.16.
- **Status bar and home indicator are handled by camera.ui.** The app's bars now run edge to edge in the Home Assistant app, in camera.ui's colors, without doubled spacing or a band in the wrong theme color.

## 0.4.0

- **camera.ui cards for dashboards.** A camera card with the snapshot tile or the full live player, a camview view as a widget with drag and drop, and the recent events strip. A click opens the camera.ui dialog with the timeline. The cards are served by the camera.ui server (2.1.13 or newer) and keep working from a local copy while it is down. Access is admins only by default; the integration options open it to all users, with an optional viewer token.
- **Recordings in the Home Assistant media browser.** Events with a recording appear under camera.ui, by camera and day, with thumbnails. A click plays the clip right away, and every entry can be sent to a media player. Clips use the sub stream by default, switchable to the main stream in the options.
- An outdated camera.ui server now shows a repair issue naming the minimum version instead of silently missing features.
- Notification pictures sent through the camera.ui Home Assistant plugin load via Home Assistant now, so they show on the phone away from home too. Needs the plugin 1.0.12.
- **The old built-in cards are replaced.** `custom:cameraui-card` keeps its name and switches to the new card by itself; its old options (`title`, `source`, `mode`, `autostart`, `snapshot_interval`) no longer apply, pick the new ones in the card editor. `custom:cameraui-grid-card` is gone: dashboards using it show "Custom element doesn't exist" until you rebuild them with the new `custom:cameraui-view-card` or a sections view.
