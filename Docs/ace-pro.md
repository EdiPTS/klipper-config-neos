# SP-5 with an Anycubic ACE Pro

The ACE Pro is driven by [Kobra-S1/ACEPRO](https://github.com/Kobra-S1/ACEPRO). These files connect it to the macros and filament presets of this repository:

| File | Contents |
| --- | --- |
| `examples/sp5-ace-pro.cfg` | Example `printer.cfg` |
| `macros/ace-pro.cfg` | Macros and general settings, for any printer with an ACE |
| `printers/sp5-ace-pro.cfg` | Lengths, sensor pin and positions of the SP-5 |

This was only tested in a simulation, with the real driver and a simulated ACE. Work through "First test" below before you start a print.

## What you need

- **A filament sensor on the toolhead, just above the extruder.** The driver uses it to see that filament has arrived or has left. The sensor on the mainboard (PA15) is too far away. The config expects it on `toolhead:PA1`, the LIMIT_0 connector of the SHT36 V2.
- **A USB cable for the ACE** with only D+, D- and GND connected. Never connect the 5V (VBUS) wire. The pinout is in the ACEPRO README.
- **A filament cutter on the toolhead, if you have one.** It sits between the extruder gears and the hotend, and its lever is pressed when the toolhead drives against a fixed stop. Without a cutter the macro shapes the filament tip instead.
- **A prime tower in the slicer**, because the SP-5 has no purge bucket.

## Install

1. Set up the filament presets first, see [filament-presets.md](filament-presets.md).
2. Install the driver by hand. Do not use its `installer.sh` for the config files: its `printer_generic_macros.cfg` replaces `PAUSE`, `RESUME` and `LOAD_FILAMENT`.

   ```
   cd ~
   git clone -b dev https://github.com/Kobra-S1/ACEPRO.git
   ~/klippy-env/bin/pip install pyserial
   ln -s ~/ACEPRO/extras/ace ~/klipper/klippy/extras/ace
   ln -s ~/ACEPRO/extras/virtual_pins.py ~/klipper/klippy/extras/virtual_pins.py
   ```

3. Copy `examples/sp5-ace-pro.cfg` to `printer.cfg` (it has the boards and pins of `sp5-pts.cfg`), or add these lines to your own `printer.cfg` after `macros/filament-presets.cfg`, in this order:

   ```
   [include ../../ACEPRO/config/ace_macros_generic.cfg]
   [include klipper-config-neos/macros/ace-pro.cfg]
   [include klipper-config-neos/printers/sp5-ace-pro.cfg]
   ```

   If your `printer.cfg` already has a `[save_variables]` section, keep only one file name: the last one in the config is used.
4. Restart the Klipper service with `sudo systemctl restart klipper`. `FIRMWARE_RESTART` does not load a new driver.

An update of `klipper-config-neos` replaces changes made inside its folder. Put your own values in `printer.cfg`, below the includes:

```
[filament_switch_sensor filament_sensor]
switch_pin: ^!toolhead:PA1

[ace]
parkposition_to_toolhead_length: 800
toolchange_load_length: 2000
```

## Values to check

| Setting | Start value | What to measure |
| --- | --- | --- |
| `switch_pin` | `^!toolhead:PA1` | `QUERY_FILAMENT_SENSOR SENSOR=filament_sensor` must say "detected" only with filament in it. If it is the other way round, remove the `!` |
| `parkposition_to_toolhead_length` | 800 | Tube from the toolhead sensor back to a place before the 4-in-1 hub, plus a little. Too short and two filaments meet in the hub |
| `toolchange_load_length` | 2000 | More than the whole tube from the ACE to the toolhead |
| `total_max_feeding_length` | 2600 | More than `toolchange_load_length` |
| `extruder_feeding_length` | 20 | More than the distance from the sensor to the extruder gears |
| `toolhead_full_purge_length` | 92 | Gears to nozzle, the same as `variable_gear_to_nozzle` |
| `toolhead_retraction_length` | 95 | `gear_to_nozzle` + 3, enough with and without the cutter |
| `variable_change_x`, `variable_change_y` | 5, 295 | Where the toolhead waits during a change. Filament comes out of the nozzle there, and nothing may be in the way |
| `variable_cut_x`, `variable_cut_y`, `variable_cut_to_x`, `variable_cut_to_y` | not set | See "Set up the cutter" |

The driver settings go in `[ace]`. The `variable_` lines go in `[gcode_macro _ACE_VARIABLE]`.

## Set up the cutter

The cutter is not used until all four positions are set. Until then the macro shapes the filament tip.

1. Unload the filament, run `G28` and raise Z by 20 mm.
2. Move the toolhead in small steps until the lever is next to its stop but not pressed. Those are `cut_x` and `cut_y`.
3. Go on in steps of 1 mm, slowly, until the lever is fully pressed. Those are `cut_to_x` and `cut_to_y`. If the motor skips or the frame bends, go back a little.
4. Put the positions in `printer.cfg`, below the includes. The numbers here only show the format:

   ```
   [gcode_macro _ACE_VARIABLE]
   variable_cut_x: 280
   variable_cut_y: 150
   variable_cut_to_x: 298
   variable_cut_to_y: 150
   ```

5. Restart, run `G28`, raise Z by 20 mm and run `CUT_TIP` without filament. The toolhead must drive to the stop, press the lever twice and go to the waiting position.

The toolhead drives in a straight line from the waiting position (X5 Y295) to `cut_x`, `cut_y` and back, so the lever must not touch anything on that line. `variable_cut_speed` (50 mm/s) and `variable_cut_count` (2) can be changed in the same place.

The piece between the cutter and the nozzle stays in the hotend. The next spool pushes it out at the waiting position.

## Slicer

Start G-code (PrusaSlicer and SuperSlicer names; use the matching ones in other slicers):

```
PRINT_START BED=[first_layer_bed_temperature] EXTRUDER={first_layer_temperature[initial_tool]} TOOL=[initial_tool]
```

End G-code:

```
PRINT_END
```

- Set four extruders that share one nozzle, relative extrusion, and a prime tower.
- Turn off the slicer's own ramming, cooling moves and filament loading, because the macros do this.
- Leave the tool change G-code empty. The slicer writes `T0` to `T3` itself.
- To purge at the waiting position instead of on a prime tower, set `default_color_change_purge_length` in `[ace]`.

The ACE takes the filament back after each print. `PRINT_END UNLOAD=0` leaves it loaded.

## Use

| Command | What it does |
| --- | --- |
| `LOAD_FILAMENT` | Asks which spool to load |
| `UNLOAD_FILAMENT` | The ACE takes the filament back |
| `T0` to `T3` | Change to that spool |
| `ACE_SLOT_PRESET` | Asks which filament preset belongs to each spool |
| `M600` | Pauses and asks which spool to load |

Choose a preset for each spool once with `ACE_SLOT_PRESET`. Every tool change then uses the pressure advance of that spool and ignores the value from the slicer. Choose again when you put another filament in the slot.

**Change that fails:** the print pauses. Fix the problem and press Resume. The change is tried again and the print continues where it stopped.

**Empty spool:** the print pauses. Put in a new spool and press Resume. To continue on another spool with the same material by itself, run this once:

```
ACE_SET_ENDLESS_SPOOL_MODE MODE=material
ACE_ENABLE_ENDLESS_SPOOL
```

**Print without the ACE:** turn off the `ACE_Pro` switch in Mainsail and feed the filament by hand. The normal load dialog, runout and `M600` then work as on the other printers, and `PRINT_START` does not need `TOOL`.

HelixScreen supports this driver itself, so its filament page can also change spools. The brand and material you set for a slot there also choose the preset of that slot, see [filament-presets.md](filament-presets.md#helixscreen).

## First test

Do this without a print, and be ready to press the emergency stop.

1. Check the sensor with `QUERY_FILAMENT_SENSOR SENSOR=filament_sensor`, with and without filament.
2. Check that the console shows the ACE as connected: `ACE_GET_STATUS`.
3. Run `G28`, then `TO_THROW_POSITION`, and see that nothing is in the way.
4. Set up the cutter as described above.
5. Heat the nozzle for your filament and run `T0`. Filament must come out of the nozzle at the end.
6. Run `T1`. Watch that T0 goes back past the hub before T1 arrives.
7. Run `UNLOAD_FILAMENT`.
8. Print something small with two colors.

A tool change homes the printer first if it is not homed yet.

## Second ACE

Set `ace_count: 2` in `[ace]` and add `[gcode_macro T4]` to `[gcode_macro T7]` in the same way as `T0`. They must stand above the `[ace]` section, so put them above the ACE includes in `printer.cfg`.
