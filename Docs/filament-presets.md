# Filament presets and filament change

A preset is a brand, a type and a pressure advance value. The preset you choose when loading filament is used in every print until you change the filament. It overrides the values from the slicer and `M572`.

## Install on the printer

1. Update `klipper-config-neos` on the printer.
2. Link the Klipper module and restart Klipper:

   ```
   ln -s ~/printer_data/config/klipper-config-neos/klippy_extras/filament_presets.py ~/klipper/klippy/extras/filament_presets.py
   echo klippy/extras/filament_presets.py >> ~/klipper/.git/info/exclude
   sudo systemctl restart klipper
   ```

3. Add this line to `printer.cfg`, after the other `[include klipper-config-neos/...]` lines, then run `FIRMWARE_RESTART`:

   ```
   [include klipper-config-neos/macros/filament-presets.cfg]
   ```

4. In HelixScreen, open **Settings > Printing > Macro Buttons** and choose `LOAD_FILAMENT` and `UNLOAD_FILAMENT` yourself instead of Auto.

The DaVinci example does not use presets, because the macros expect one runout sensor named `filament_sensor` and the DaVinci has two.

Do step 2 before step 3, because Klipper stops with an error if the module is missing. Without the line in step 3, a printer keeps the old `LOAD_FILAMENT` and `UNLOAD_FILAMENT`.

Presets are saved in `~/printer_data/config/filament_presets.json`, outside this repository.

## Create presets

```
FILAMENT_PRESET_SAVE BRAND="eSun" TYPE="PETG" ADVANCE=0.054
FILAMENT_PRESET_SAVE BRAND="eSun" TYPE="PLA+" ADVANCE=0.04 TEMP=215
```

`TEMP` is the loading temperature. Without it, the temperature follows the filament type (`type_temps` in `macros/filament-presets.cfg`). Other commands: `FILAMENT_PRESET_LIST`, `FILAMENT_PRESET_DELETE`, `FILAMENT_PRESET_SELECT`, `FILAMENT_PRESET_CLEAR`.

### Starting values

These are the pressure advance values from the old `filament/` folder (`SET_FILAMENT_PROFILE`). Use them for your first presets, then tune each filament.

| Hotend | PLA | PETG | ABS | PC | CFPC |
|---|---|---|---|---|---|
| SP5 Diamond, TZ | 0.04 | 0.054 | 0.038 | 0 | 0 |
| Stealthburner, TZ | 0.022 | 0.042 | 0.028 | 0 | 0 |
| MK3S and Neos i3, E3D | 0.05 | 0.08 | 0.04 | 0.067 | 0.05 |
| Ender 5 Plus, Manta Volcano | 0 | 0.11 | 0 | 0 | 0 |

If your slicer calls `SET_FILAMENT_PROFILE`, remove that line from its G-code. The macro no longer exists.

## HelixScreen

The filament you choose in HelixScreen also selects your filament preset. Klipper reads the choice from Moonraker every 3 seconds, so allow up to 10 seconds. After updating this repository, restart the Klipper service once with `sudo systemctl restart klipper`, because `FIRMWARE_RESTART` does not load a new `filament_presets.py`.

| In HelixScreen | What happens to the preset |
|---|---|
| Set brand and material of the external spool (tap the spool on the Filament panel) | The preset of that brand and type is used from now on |
| Set brand and material of an ACE slot | The preset is linked to that slot, as with `ACE_SLOT_PRESET` |
| Finish **Pressure Advance Tuning** | The result is saved in the preset of the filament that is loaded, or was printed last |
| Save a pressure advance on a lane | The result is saved in the preset of that lane |
| Clear the spool | The preset is no longer used |

- **Names:** the brand must be the same, capitals do not matter. The type is compared with the product name first (`PLA+`), then with the material (`PLA`). Your preset `eSun PLA+` therefore matches the product "PLA+" of eSUN.
- **No preset with that name:** no preset is used, so the pressure advance comes from `printer.cfg` or the slicer, and the console says so. After you calibrate in HelixScreen, the preset is created and selected.
- **The last choice counts.** A filament chosen in `LOAD_FILAMENT` or Mainsail stays until you change the spool in HelixScreen. HelixScreen does not show that choice, because nothing is written to its data.
- With an ACE Pro, only the slots are read. While the `ACE_Pro` switch is off, choose the filament in `LOAD_FILAMENT`.
- A spool without a brand uses the preset of the brand "Generic".
- `LOAD_FILAMENT` shows the filament from HelixScreen as the first button.
- A calibration from before this was installed is not used, because it may belong to another filament.

If nothing happens, look in `klippy.log` for "unable to read HelixScreen data". Moonraker must run on the same computer with `127.0.0.1` in its `trusted_clients`. Another address goes in `moonraker_url`, and `helixscreen_sync: False` turns this off. Both belong in `[filament_presets]`.

## Load, unload and change

- `LOAD_FILAMENT` asks for the brand and type, heats, feeds, purges and parks the filament in the cooling tube.
- `UNLOAD_FILAMENT` uses the same moves as before and clears the preset.
- `M600`, or the runout sensor, pauses the print and opens a "Change filament" dialog: unload, load the same or another filament, purge, resume.
- `RESUME` is refused while the runout sensor sees no filament. If no sensor is connected, run `SET_FILAMENT_SENSOR SENSOR=filament_sensor ENABLE=0`.
- The print resumes at its old nozzle temperature. After changing to another type, set the new temperature once the print has resumed.

Set these lengths, in mm, for your printer:

- `variable_gear_to_nozzle` (toolhead file): extruder gears to nozzle tip. `LOAD_FILAMENT` feeds this length plus the purge.
- `variable_unload_length` (toolhead file): how far `UNLOAD_FILAMENT` pulls the filament back in total.
- `variable_cooling_tube_position` (hotend file): how far the filament is parked back after loading, pausing and printing.
