# Filament presets: a pressure advance value per filament brand and type
#
# The selected preset is remembered across restarts and applied at every
# print start, until another preset is selected or the selection is cleared.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import os, json, math, logging

CMD_PA = "SET_PRESSURE_ADVANCE"
MAX_NAME = 40
# Characters that would break g-code quoting or on-screen prompt buttons
BAD_CHARS = "\"'|;#\\"
# Nozzle temperature for loading, by how the filament type starts. Used when
# a preset has no temperature of its own.
DEFAULT_TYPE_TEMPS = ("PLA=215, PETG=240, PCTG=250, ABS=250, ASA=250, TPU=225,"
                      " HIPS=235, PA=260, PC=270")

class FilamentPresets:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.filename = os.path.expanduser(config.get('filename'))
        self.extruder_name = config.get('extruder', 'extruder')
        self.override_slicer = config.getboolean('override_slicer', True)
        self.default_load_temp = config.getfloat(
            'default_load_temp', 220., minval=150., maxval=500.)
        self.type_temps = {}
        for item in config.getlist('type_temps',
                                   DEFAULT_TYPE_TEMPS.split(',')):
            try:
                name, temp = item.split('=')
                temp = self._check_temp(float(temp))
                if not name.strip() or temp is None:
                    raise ValueError("missing name or temperature")
            except ValueError as e:
                raise config.error("Invalid type_temps entry '%s' in"
                                   " [filament_presets]: %s" % (item, e))
            self.type_temps[name.strip().lower()] = temp
        aio = self.printer.load_object(config, 'aio_executor')
        self.executor = aio.allocate_executor("fil_presets")
        self.presets = []
        self.loaded = None
        self.status = {}
        try:
            self._read_file()
        except Exception as e:
            logging.exception("filament_presets: unable to read file")
            raise config.error("Unable to read filament presets from '%s': %s"
                               % (self.filename, e))
        self._update_status()
        self.prev_pa_handler = None
        self.did_notify = False
        self.gcode = self.printer.lookup_object('gcode')
        for name in ['SAVE', 'DELETE', 'LIST', 'SELECT', 'CLEAR']:
            self.gcode.register_command(
                'FILAMENT_PRESET_' + name, getattr(self, 'cmd_' + name),
                desc=getattr(self, 'cmd_%s_help' % (name,)))
        self.printer.register_event_handler("klippy:connect",
                                            self._handle_connect)
        self.printer.register_event_handler("klippy:ready", self._apply_loaded)
        self.printer.register_event_handler("virtual_sdcard:reset_file",
                                            self._handle_reset_file)
    # Storage
    def _read_file(self):
        def read():
            if not os.path.exists(self.filename):
                return None
            with open(self.filename, "r", encoding="utf-8") as f:
                return json.load(f)
        data = self.executor.submit(read)
        if data is None:
            return
        presets = []
        for p in data['presets']:
            pa = float(p['pressure_advance'])
            if not 0. <= pa <= 2.:
                raise ValueError("pressure_advance %s is out of range" % (pa,))
            preset = {'brand': self._check_name(p['brand']),
                      'type': self._check_name(p['type']),
                      'pressure_advance': pa,
                      'load_temp': self._check_temp(p.get('load_temp'))}
            if self._find(preset['brand'], preset['type'], presets) is not None:
                raise ValueError("%s is listed twice" % (self._label(preset),))
            presets.append(preset)
        self.presets = presets
        loaded = data.get('loaded')
        if loaded is not None:
            self.loaded = self._find(loaded['brand'], loaded['type'])
            if self.loaded is None:
                raise ValueError("the loaded filament has no preset")
    def _commit(self, gcmd, presets, loaded):
        # Write to a temporary file first, so that a power loss can not leave
        # a half written file behind
        data = {'version': 1, 'presets': presets, 'loaded': None}
        if loaded is not None:
            data['loaded'] = {k: loaded[k] for k in ('brand', 'type')}
        def write():
            tmpname = self.filename + ".tmp"
            with open(tmpname, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmpname, self.filename)
        try:
            self.executor.submit(write)
        except Exception:
            logging.exception("filament_presets: unable to write file")
            raise gcmd.error("Unable to save filament presets to '%s'"
                             % (self.filename,))
        self.presets = presets
        self.loaded = loaded
        self._update_status()
    # Helpers
    def _check_name(self, name):
        name = " ".join(name.split())
        if not name or len(name) > MAX_NAME:
            raise ValueError("Names must have 1 to %d characters" % (MAX_NAME,))
        if not name.isprintable() or any(c in BAD_CHARS for c in name):
            raise ValueError("Name '%s' may not contain any of %s"
                             % (name, " ".join(BAD_CHARS)))
        return name
    def _check_temp(self, temp):
        # Nozzle temperature to load and unload at, or None if not set
        if not temp:
            return None
        if not 150. <= float(temp) <= 500.:
            raise ValueError("The load temperature must be from 150 to 500")
        return float(temp)
    def _get_load_temp(self, preset):
        if preset['load_temp'] is not None:
            return preset['load_temp']
        ftype = preset['type'].lower()
        matches = [n for n in self.type_temps if ftype.startswith(n)]
        if matches:
            return self.type_temps[max(matches, key=len)]
        return self.default_load_temp
    def _get_names(self, gcmd):
        try:
            return (self._check_name(gcmd.get('BRAND')),
                    self._check_name(gcmd.get('TYPE')))
        except ValueError as e:
            raise gcmd.error(str(e))
    def _find(self, brand, ftype, presets=None):
        key = (brand.lower(), ftype.lower())
        for p in (self.presets if presets is None else presets):
            if (p['brand'].lower(), p['type'].lower()) == key:
                return p
        return None
    def _get_preset(self, gcmd):
        brand, ftype = self._get_names(gcmd)
        preset = self._find(brand, ftype)
        if preset is None:
            raise gcmd.error("No filament preset for %s %s" % (brand, ftype))
        return preset
    def _label(self, preset):
        return "%s %s" % (preset['brand'], preset['type'])
    def _describe(self, preset):
        return "%s: pressure advance %.4f, loads at %.0f C" % (
            self._label(preset), preset['pressure_advance'],
            self._get_load_temp(preset))
    # Pressure advance
    def _get_stepper(self):
        extruder = self.printer.lookup_object(self.extruder_name, None)
        return getattr(extruder, 'extruder_stepper', None)
    def _handle_connect(self):
        if self._get_stepper() is None:
            raise self.printer.config_error(
                "filament_presets: '%s' is not an extruder with a stepper"
                % (self.extruder_name,))
        # Wrap SET_PRESSURE_ADVANCE
        self.prev_pa_handler = self.gcode.register_command(CMD_PA, None)
        self.gcode.register_command(CMD_PA, self.cmd_SET_PRESSURE_ADVANCE,
                                    desc="Set pressure advance parameters")
    def _set_pa(self, value):
        # Call the original command, bypassing the slicer check below
        line = "%s EXTRUDER=%s ADVANCE=%.6f" % (
            CMD_PA, self.extruder_name, value)
        self.prev_pa_handler(self.gcode.create_gcode_command(CMD_PA, line, {}))
    def _apply_loaded(self):
        if self.loaded is not None:
            self._set_pa(self.loaded['pressure_advance'])
    def _handle_reset_file(self):
        # Sent when a print file is loaded and when it is unloaded
        self.did_notify = False
        self._apply_loaded()
    def _is_from_print_file(self):
        sdcard = self.printer.lookup_object('virtual_sdcard', None)
        if sdcard is None or not sdcard.is_cmd_from_sd():
            return False
        # A tuning tower must be able to vary the value during its print
        tower = self.printer.lookup_object('tuning_tower', None)
        return tower is None or not tower.is_active()
    def cmd_SET_PRESSURE_ADVANCE(self, gcmd):
        if (self.loaded is None or not self.override_slicer
            or gcmd.get('ADVANCE', None) is None
            or not self._is_from_print_file()):
            self.prev_pa_handler(gcmd)
            return
        active = self.printer.lookup_object('toolhead').get_extruder()
        if gcmd.get('EXTRUDER', active.get_name()) != self.extruder_name:
            self.prev_pa_handler(gcmd)
            return
        if not self.did_notify:
            self.did_notify = True
            gcmd.respond_info(
                "Ignoring pressure advance %s from the print file, using %.4f"
                " from filament preset %s"
                % (gcmd.get('ADVANCE'), self.loaded['pressure_advance'],
                   self._label(self.loaded)))
        smooth_time = gcmd.get('SMOOTH_TIME', None)
        if smooth_time is not None:
            line = "%s EXTRUDER=%s SMOOTH_TIME=%s" % (
                CMD_PA, self.extruder_name, smooth_time)
            self.prev_pa_handler(
                self.gcode.create_gcode_command(CMD_PA, line, {}))
    # Status
    def _export(self, preset):
        # load_temp is the temperature to use. has_own_temp tells whether it
        # was set on the preset or comes from the filament type.
        return dict(preset, load_temp=self._get_load_temp(preset),
                    has_own_temp=preset['load_temp'] is not None)
    def _update_status(self):
        # Build new objects, so that subscribed clients see the change
        self.status = {
            'presets': [self._export(p) for p in self.presets],
            'loaded': self._export(self.loaded) if self.loaded else None,
            'default_load_temp': self.default_load_temp,
            'override_slicer': self.override_slicer}
    def get_status(self, eventtime):
        return self.status
    # Commands
    cmd_SAVE_help = "Create or update a filament preset"
    def cmd_SAVE(self, gcmd):
        brand, ftype = self._get_names(gcmd)
        pa = gcmd.get_float('ADVANCE', minval=0., maxval=2.)
        if not math.isfinite(pa):
            raise gcmd.error("ADVANCE must be a number from 0 to 2")
        old = self._find(brand, ftype)
        # An update without TEMP keeps the temperature, TEMP=0 removes it
        temp = gcmd.get_float('TEMP', old and old['load_temp'])
        try:
            temp = self._check_temp(temp)
        except ValueError as e:
            raise gcmd.error(str(e))
        preset = {'brand': brand, 'type': ftype, 'pressure_advance': pa,
                  'load_temp': temp}
        presets = [p for p in self.presets if p is not old] + [preset]
        presets.sort(key=lambda p: (p['brand'].lower(), p['type'].lower()))
        is_loaded = old is not None and old is self.loaded
        self._commit(gcmd, presets, preset if is_loaded else self.loaded)
        if is_loaded:
            self._apply_loaded()
        gcmd.respond_info("%s filament preset %s" % (
            "Saved" if old is None else "Updated", self._describe(preset)))
    cmd_DELETE_help = "Delete a filament preset"
    def cmd_DELETE(self, gcmd):
        preset = self._get_preset(gcmd)
        if preset is self.loaded:
            raise gcmd.error("%s is the loaded filament. Run"
                             " FILAMENT_PRESET_CLEAR before deleting it"
                             % (self._label(preset),))
        self._commit(gcmd, [p for p in self.presets if p is not preset],
                     self.loaded)
        gcmd.respond_info("Deleted filament preset %s" % (self._label(preset),))
    cmd_LIST_help = "List the filament presets"
    def cmd_LIST(self, gcmd):
        if not self.presets:
            gcmd.respond_info("No filament presets")
            return
        gcmd.respond_info("\n".join(
            self._describe(p) + (" (loaded)" if p is self.loaded else "")
            for p in self.presets))
    cmd_SELECT_help = "Set the loaded filament and use its preset"
    def cmd_SELECT(self, gcmd):
        preset = self._get_preset(gcmd)
        self._commit(gcmd, self.presets, preset)
        self._apply_loaded()
        gcmd.respond_info("Loaded filament is %s, pressure advance %.4f"
                          % (self._label(preset), preset['pressure_advance']))
    cmd_CLEAR_help = "Forget the loaded filament"
    def cmd_CLEAR(self, gcmd):
        if self.loaded is not None:
            self._commit(gcmd, self.presets, None)
            self._set_pa(self._get_stepper().config_pa)
        gcmd.respond_info("No filament selected, using the pressure advance"
                          " from the printer config")

def load_config(config):
    return FilamentPresets(config)
