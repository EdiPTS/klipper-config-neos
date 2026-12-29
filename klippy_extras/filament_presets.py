# Filament presets: a pressure advance value per filament brand and type
#
# The selected preset is remembered across restarts and applied at every
# print start, until another preset is selected or the selection is cleared.
#
# HelixScreen keeps the filament of each spool and its calibration results in
# Moonraker's database. With helixscreen_sync they are read from there: the
# filament chosen on the screen selects the preset of that brand and type, and
# a calibrated pressure advance is stored in the preset. Nothing is written to
# HelixScreen's data.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import os, json, math, logging, urllib.request

CMD_PA = "SET_PRESSURE_ADVANCE"
MAX_NAME = 40
# Characters that would break g-code quoting or on-screen prompt buttons
BAD_CHARS = "\"'|;#\\"
# Nozzle temperature for loading, by how the filament type starts. Used when
# a preset has no temperature of its own.
DEFAULT_TYPE_TEMPS = ("PLA=215, PETG=240, PCTG=250, ABS=250, ASA=250, TPU=225,"
                      " HIPS=235, PA=260, PC=270")

# HelixScreen keeps its spools in "lane_data". With the ACEPRO driver it uses
# its own namespace instead, because that driver overwrites lane_data.
LANE_NAMESPACES = ("lane_data", "helix-screen-ace-overrides")
RESULT_NAMESPACE = "helix-screen"
RESULT_KEY = "pressure_advance"
POLL_TIME = 3.
POLL_TIME_ERROR = 30.
EXTERNAL = "external"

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
        self.moonraker_url = config.get(
            'moonraker_url', "http://127.0.0.1:7125").rstrip('/')
        self.helix_sync = config.getboolean('helixscreen_sync', True)
        # What HelixScreen said last, by lane number or EXTERNAL. Saved, so
        # that a restart does not undo a choice made elsewhere since then.
        self.helix = {}
        self.helix_result_time = None
        self.helix_prev = {}
        self.helix_pending = None
        self.helix_failed = self.helix_has_result = False
        self.helix_polls = 0
        self.print_filament = None
        self.presets = []
        self.loaded = None
        # The preset of each spool in an ACE Pro, by tool number as a string
        self.slots = None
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
        for name in ['SAVE', 'DELETE', 'LIST', 'SELECT', 'CLEAR', 'SLOT']:
            self.gcode.register_command(
                'FILAMENT_PRESET_' + name, getattr(self, 'cmd_' + name),
                desc=getattr(self, 'cmd_%s_help' % (name,)))
        self.printer.register_event_handler("klippy:connect",
                                            self._handle_connect)
        self.printer.register_event_handler("klippy:ready", self._handle_ready)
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
        self.slots = data.get('slots')
        helix = data.get('helixscreen') or {}
        self.helix = {k: dict(v) for k, v in helix.get('spools', {}).items()}
        self.helix_result_time = helix.get('result_time')
    def _commit(self, gcmd, presets, loaded):
        # Write to a temporary file first, so that a power loss can not leave
        # a half written file behind
        data = {'version': 1, 'presets': presets, 'loaded': None}
        if loaded is not None:
            data['loaded'] = {k: loaded[k] for k in ('brand', 'type')}
        if self.slots is not None:
            data['slots'] = self.slots
        if self.helix or self.helix_result_time is not None:
            data['helixscreen'] = {'spools': self.helix,
                                   'result_time': self.helix_result_time}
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
        helix = self.helix.get(EXTERNAL)
        self.status = {
            'helixscreen': helix and self._export_helix(helix),
            'presets': [self._export(p) for p in self.presets],
            'slots': self.slots or {},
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
        self._store_preset(gcmd, preset)
        self._apply_waiting(gcmd)
    def _store_preset(self, gcmd, preset):
        old = self._find(preset['brand'], preset['type'])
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
        self._select(gcmd, self._get_preset(gcmd))
    def _select(self, gcmd, preset):
        self._commit(gcmd, self.presets, preset)
        self._apply_loaded()
        gcmd.respond_info("Loaded filament is %s, pressure advance %.4f"
                          % (self._label(preset), preset['pressure_advance']))
    cmd_CLEAR_help = "Forget the loaded filament"
    def cmd_CLEAR(self, gcmd):
        self._clear(gcmd)
    def _clear(self, gcmd):
        if self.loaded is not None:
            self._commit(gcmd, self.presets, None)
            self._set_pa(self._get_stepper().config_pa)
        gcmd.respond_info("No filament selected, using the pressure advance"
                          " from the printer config")
    cmd_SLOT_help = "Set the filament preset of an ACE Pro spool"
    def cmd_SLOT(self, gcmd):
        slot = str(gcmd.get_int('SLOT', minval=0))
        preset = None
        if not gcmd.get_int('CLEAR', 0):
            preset = self._get_preset(gcmd)
        self._set_slot(gcmd, slot, preset)
    def _set_slot(self, gcmd, slot, preset):
        slots = {k: v for k, v in (self.slots or {}).items() if k != slot}
        if preset is not None:
            slots[slot] = {k: preset[k] for k in ('brand', 'type')}
        self.slots = slots
        self._commit(gcmd, self.presets, self.loaded)
        gcmd.respond_info("T%s uses %s" % (
            slot, self._label(preset) if preset else "no filament preset"))
    def _import_slots(self):
        # They were in [save_variables] before. The ACEPRO driver rewrites that
        # file on its own, which could undo a change.
        variables = self.printer.lookup_object('save_variables', None)
        if self.slots is not None or variables is None:
            return
        old = variables.get_status(0)['variables'].get('ace_pro_presets', {})
        self.slots = {str(tool): {'brand': name[0], 'type': name[1]}
                      for tool, name in old.items()}
        self._update_status()
    # HelixScreen: reading its data
    def _handle_ready(self):
        self._import_slots()
        self._apply_loaded()
        if self.helix_sync:
            self.gcode.register_command('_FILAMENT_PRESET_HELIXSCREEN',
                                        self.cmd_HELIXSCREEN)
            self.reactor = self.printer.get_reactor()
            aio = self.printer.lookup_object('aio_executor')
            self.helix_executor = aio.allocate_executor("fil_helix")
            self.reactor.register_timer(self._helix_timer,
                                        self.reactor.monotonic() + POLL_TIME)
    def _rpc(self, requests):
        # Moonraker logs each failed request, so only ask for what exists
        calls = [{'jsonrpc': "2.0", 'id': i, 'method': method, 'params': params}
                 for i, (method, params) in enumerate(requests)]
        req = urllib.request.Request(
            self.moonraker_url + "/server/jsonrpc",
            json.dumps(calls).encode(), {'Content-Type': "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=2.) as resp:
            answers = {a['id']: a.get('result') for a in json.load(resp)}
        return [answers.get(i) or {} for i in range(len(calls))]
    def _read_helix(self, want_results):
        # Runs in a thread. Returns the lane records and the last calibration
        # result, which is None if it was not read this time.
        db_list = self._rpc([("server.database.list", {})])[0]
        if 'namespaces' not in db_list:
            raise ValueError("Moonraker did not list its database")
        requests = [("server.database.get_item", {'namespace': ns})
                    for ns in LANE_NAMESPACES if ns in db_list['namespaces']]
        count = len(requests)
        if RESULT_NAMESPACE not in db_list['namespaces']:
            want_results = False
            result = {}
        else:
            result = None
        if want_results:
            params = {'namespace': RESULT_NAMESPACE}
            if self.helix_has_result:
                params['key'] = RESULT_KEY
            requests.append(("server.database.get_item", params))
        answers = self._rpc(requests) if requests else []
        if any('value' not in a for a in answers):
            raise ValueError("Moonraker did not return its database")
        records = []
        for a in answers[:count]:
            records.extend(a['value'].values())
        if want_results:
            result = answers[-1]['value']
            if not self.helix_has_result:
                result = result.get(RESULT_KEY)
            result = (result or {}).get('last') or {}
        return records, result
    def _helix_timer(self, eventtime):
        # The whole namespace is large, so look for the first result less often
        want = self.helix_has_result or self.helix_polls % 5 == 0
        self.helix_polls += 1
        try:
            records, result = self.helix_executor.submit(self._read_helix, want)
            if result:
                self.helix_has_result = True
            self._check_helix(records, result)
            self.helix_failed = False
        except self.printer.command_error as e:
            logging.warning("filament_presets: HelixScreen sync: %s", e)
        except Exception as e:
            self.helix_has_result = False
            if not self.helix_failed:
                self.helix_failed = True
                logging.warning("filament_presets: unable to read HelixScreen"
                                " data from Moonraker: %s", e)
            return self.reactor.monotonic() + POLL_TIME_ERROR
        return self.reactor.monotonic() + POLL_TIME
    def _get_ace(self):
        # Status of the ACEPRO driver while it feeds the filament
        ace = self.printer.lookup_object('ace_state', None)
        if ace is None:
            return None
        status = ace.get_status(self.reactor.monotonic())
        return status if status.get('ace_pro_enabled') else None
    def _get_ace_material(self, lane):
        obj = self.printer.lookup_object('ace_instance_%d' % (lane // 4,), None)
        if obj is None:
            return None
        slots = obj.get_status(self.reactor.monotonic()).get('slots') or []
        for slot in slots:
            if slot.get('tool') == lane:
                return slot.get('material')
        return None
    def _parse_record(self, rec):
        # Returns (key, spool), with None for a spool without brand and type
        if (not isinstance(rec, dict) or rec.get('writer') != "helixscreen"
            or rec.get('helix_firmware_copy')):
            return None
        key = EXTERNAL
        ftype = rec.get('filament_type') or rec.get('material')
        if rec.get('lane_name') != "bypass":
            if self.printer.lookup_object('gcode_macro _ACE_USE_PRESET',
                                          None) is None:
                return None
            lane = int(rec['lane'])
            key = str(lane)
            # The ACEPRO driver keeps the material. The fingerprint is the
            # material that HelixScreen sent to it.
            ftype = (ftype or rec.get('helix_fingerprint')
                     or self._get_ace_material(lane))
        if not ftype or ftype.lower() == "unknown":
            return key, None
        pa = rec.get('pressure_advance')
        if (not isinstance(pa, (int, float)) or not 0. <= pa <= 2.):
            pa = None
        try:
            spool = {'brand': self._check_name(rec.get('vendor_name')
                                               or "Generic"),
                     'type': self._check_name(ftype), 'pa': pa}
        except ValueError:
            return key, None
        try:
            product = self._check_name(rec['helix_product_name'])
            if product.lower().startswith(spool['brand'].lower() + " "):
                product = product[len(spool['brand']) + 1:]
            spool['product'] = product
        except (KeyError, AttributeError, ValueError):
            spool['product'] = None
        return key, spool
    def _is_same_filament(self, a, b):
        return a and b and all(a[k] == b[k] for k in
                               ('brand', 'type', 'product'))
    def _check_helix(self, records, result):
        stats = self.printer.lookup_object('print_stats', None)
        state = stats and stats.get_status(self.reactor.monotonic())['state']
        if state == "printing":
            self.print_filament = self._get_current() or self.print_filament
        spools = {}
        for rec in records:
            try:
                item = self._parse_record(rec)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if item is not None:
                spools[item[0]] = item[1]
        # An edit reaches the database in steps, so wait until it is stable
        prev, self.helix_prev = self.helix_prev, spools
        ace = self._get_ace()
        changes = []
        for key in sorted(set(spools) | set(self.helix)):
            new, old = spools.get(key), self.helix.get(key)
            if new != prev.get(key) or (key == EXTERNAL and ace is not None):
                continue
            if new is None:
                if old is not None and state not in ("printing", "paused"):
                    changes.append((key, None))
            elif (not self._is_same_filament(new, old)
                  or (new['pa'] is not None and new['pa'] != old['pa'])):
                changes.append((key, new))
        if result is not None:
            updated = result.get('updated') or ""
            if updated == self.helix_result_time:
                result = None
        if changes or result is not None:
            self.helix_pending = (changes, result)
            self.gcode.run_script('_FILAMENT_PRESET_HELIXSCREEN')
    # HelixScreen: using its data. This runs as a command, so that it does not
    # get between the commands of a macro.
    def cmd_HELIXSCREEN(self, gcmd):
        pending, self.helix_pending = self.helix_pending, None
        if pending is None:
            return
        changes, result = pending
        for key, spool in changes:
            old = self.helix.get(key)
            if spool is None:
                self._remove_spool(gcmd, key, old)
            elif not self._is_same_filament(spool, old):
                self._change_spool(gcmd, key, spool)
            else:
                self.helix = dict(self.helix,
                                  **{key: dict(old, pa=spool['pa'])})
                self._save_pa(gcmd, spool, spool['pa'])
        if result is not None:
            first = self.helix_result_time is None
            self.helix_result_time = result.get('updated') or ""
            # An older result may belong to another filament
            if not first:
                self._use_result(gcmd, result)
        self._commit(gcmd, self.presets, self.loaded)
    def _match(self, spool):
        # A preset named after the product goes before one with only the type
        preset = None
        if spool.get('product'):
            preset = self._find(spool['brand'], spool['product'])
        return preset or self._find(spool['brand'], spool['type'])
    def _export_helix(self, spool):
        preset = self._match(spool)
        return {'brand': spool['brand'],
                'type': spool.get('product') or spool['type'],
                'preset': preset and self._export(preset)}
    def _change_slot(self, gcmd, slot, preset):
        self._set_slot(gcmd, slot, preset)
        self.gcode.run_script_from_command("_ACE_USE_PRESET")
    def _change_spool(self, gcmd, key, spool):
        if self._match(spool) is None and spool['pa'] is not None:
            self._save_pa(gcmd, spool, spool['pa'])
        preset = self._match(spool)
        self.helix = dict(self.helix,
                          **{key: dict(spool, waiting=preset is None)})
        if preset is None:
            gcmd.respond_info(
                "There is no filament preset for %s, chosen in HelixScreen."
                " Calibrate its pressure advance in HelixScreen or run"
                " FILAMENT_PRESET_SAVE" % (self._label(
                    dict(spool, type=spool['product'] or spool['type'])),))
        if key != EXTERNAL:
            self._change_slot(gcmd, key, preset)
        elif preset is None:
            if self.loaded is not None:
                self._clear(gcmd)
        elif preset is not self.loaded:
            self._select(gcmd, preset)
    def _get_slot_preset(self, slot):
        name = (self.slots or {}).get(slot)
        return name and self._find(name['brand'], name['type'])
    def _remove_spool(self, gcmd, key, old):
        # Only undo what was set from HelixScreen
        self.helix = {k: v for k, v in self.helix.items() if k != key}
        preset = self._match(old)
        if preset is None:
            return
        if key != EXTERNAL:
            if self._get_slot_preset(key) is preset:
                self._change_slot(gcmd, key, None)
        elif preset is self.loaded:
            self._clear(gcmd)
    def _apply_waiting(self, gcmd):
        # A preset was saved: use it for spools that were chosen without one
        for key, spool in sorted(self.helix.items()):
            preset = self._match(spool)
            if not spool.get('waiting') or preset is None:
                continue
            self.helix = dict(self.helix, **{key: dict(spool, waiting=False)})
            if key != EXTERNAL:
                if self._get_slot_preset(key) is None:
                    self._change_slot(gcmd, key, preset)
            elif self.loaded is None and self._get_ace() is None:
                self._select(gcmd, preset)
    def _save_pa(self, gcmd, spool, pa):
        old = self._match(spool)
        if old is None:
            # Products of one type can differ, so name it after the product
            preset = {'brand': spool['brand'],
                      'type': spool.get('product') or spool['type'],
                      'pressure_advance': pa, 'load_temp': None}
            temp = self._get_load_temp(dict(preset, type=spool['type']))
            if temp != self._get_load_temp(preset):
                preset['load_temp'] = temp
        elif abs(old['pressure_advance'] - pa) < 0.00005:
            return
        else:
            preset = dict(old, pressure_advance=pa)
        gcmd.respond_info("New pressure advance %.4f from HelixScreen" % (pa,))
        self._store_preset(gcmd, preset)
        self._apply_waiting(gcmd)
    def _get_current(self):
        # The filament in the extruder, which may not have a preset yet
        if self.loaded is not None:
            return self.loaded
        ace = self._get_ace()
        if ace is not None:
            spool = self.helix.get(str(ace.get('current_index')))
        else:
            spool = self.helix.get(EXTERNAL)
        return spool if spool and spool.get('waiting') else None
    def _use_result(self, gcmd, result):
        pa = result.get('k')
        if (not isinstance(pa, (int, float)) or not 0. <= pa <= 2.
            or result.get('extruder') != self.extruder_name):
            return
        # The ACE may have taken the filament back at the end of the test print
        filament = self._get_current() or self.print_filament
        if filament is None:
            gcmd.respond_info(
                "Pressure advance %.4f from HelixScreen was not saved in a"
                " filament preset, because no filament is selected" % (pa,))
            return
        self._save_pa(gcmd, filament, pa)

def load_config(config):
    return FilamentPresets(config)
