# Filament presets and filament change

A preset is a brand, a type and a pressure advance value. The preset you choose when loading filament is used in every print until you change the filament. It overrides the values from the slicer, `SET_FILAMENT_PROFILE` and `M572`.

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

Do step 2 before step 3, because Klipper stops with an error if the module is missing. Without the line in step 3, a printer keeps the old `LOAD_FILAMENT` and `UNLOAD_FILAMENT`.

Presets are saved in `~/printer_data/config/filament_presets.json`, outside this repository.

## Create presets

```
FILAMENT_PRESET_SAVE BRAND="eSun" TYPE="PETG" ADVANCE=0.054
FILAMENT_PRESET_SAVE BRAND="eSun" TYPE="PLA+" ADVANCE=0.04 TEMP=215
```

`TEMP` is the loading temperature. Without it, the temperature follows the filament type (`type_temps` in `macros/filament-presets.cfg`). Other commands: `FILAMENT_PRESET_LIST`, `FILAMENT_PRESET_DELETE`, `FILAMENT_PRESET_SELECT`, `FILAMENT_PRESET_CLEAR`.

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
