"""MicrogridUP's conventions for an uploaded circuit, applied to clean files written by hand in omf's strict form.

These tests call microgridup_validation.apply_circuit_conventions() directly, so they need no OpenDSS and run with any omf that has dssToTree() and
treeToDss(). The tests of the upload route, which runs omf's import first, are in test_circuit_upload.py.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import microgridup_validation as validation


# - A small circuit in the strict form of the import's clean file, with one load and real coordinates. Each test adds its own lines before
#   "makebuslist"
BASE = """clear
set defaultbasefreq=60
new object=circuit.campus basekv=12.47 bus1=source
new object=line.main bus1=source.1.2.3 bus2=site.1.2.3 phases=3
new object=load.clinic bus1=site.1.2.3 phases=3 kv=12.47 kw=100 kvar=20
{extra}makebuslist
set voltagebases=(12.47)
calcvoltagebases
setbusxy bus=source x=-71 y=42
setbusxy bus=site x=-71.01 y=42.01
"""

PVSITE = ('new object=pvsystem.pvsite phases=3 bus1=site.1.2.3 kv=0.48 kva=112 pmpp=112 irradiance=1 pf=1 %cutin=0.01 %cutout=0.01 '
	'yearly=pv_gen\n')


class ConventionTests(unittest.TestCase):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.folder = Path(temp.name)
		self.clean = self.folder / 'circuit.dss'
		self.log = self.folder / 'importWarning.txt'

	def apply(self, extra, log=None):
		'''Write the circuit with the extra lines, and an importWarning.txt of the import when log is given, then apply the conventions'''
		self.clean.write_text(BASE.format(extra=extra))
		if log is not None:
			self.log.write_text(log)
		return validation.apply_circuit_conventions(self.clean, self.log)

	def lines(self, word):
		return [line for line in self.clean.read_text().splitlines() if word in line]

	def problems(self, extra):
		'''Apply the conventions to a circuit that breaks some of them, and return the lines of the error'''
		self.clean.write_text(BASE.format(extra=extra))
		before = self.clean.read_text()
		with self.assertRaises(ValueError) as caught:
			validation.apply_circuit_conventions(self.clean, self.log)
		# - A refused circuit leaves both files as they were
		self.assertEqual(self.clean.read_text(), before)
		self.assertFalse(self.log.exists())
		heading, *problems = str(caught.exception).split('\n')
		self.assertEqual(heading, 'MicrogridUP can\'t use the uploaded circuit as it is.')
		return [problem.removeprefix('- ') for problem in problems]

	def test_a_circuit_that_meets_every_convention_is_left_alone(self):
		self.clean.write_text(BASE.format(extra='new object=generator.solar_roof_existing bus1=site.1.2.3 phases=3 kv=12.47 kw=50 pf=1\n'))
		before = self.clean.read_text()
		self.assertEqual(validation.apply_circuit_conventions(self.clean, self.log), [])
		self.assertEqual(self.clean.read_text(), before)
		self.assertFalse(self.log.exists())

	def test_a_pvsystem_becomes_a_solar_generator_with_its_pmpp_as_kw(self):
		sentences = self.apply(PVSITE, log='A sentence of the import.\n')
		self.assertEqual(self.lines('pvsystem'), [])
		self.assertEqual(self.lines('generator.'), ['new object=generator.solar_pvsite_existing bus1=site.1.2.3 phases=3 kv=0.48 kw=112 pf=1'])
		expected = ('pvsystem.pvsite was replaced by generator.solar_pvsite_existing with kw=112 from its Pmpp, because MicrogridUP counts existing '
			'solar only as a generator named solar_..._existing. Its kva=112, irradiance=1, %cutin=0.01, %cutout=0.01 and yearly=pv_gen were '
			'dropped, and MicrogridUP uses REopt\'s solar production for the site in place of its load shape.')
		self.assertEqual(sentences, [expected])
		# - The sentence goes after the import's own sentences
		self.assertEqual(self.log.read_text(), f'A sentence of the import.\n{expected}\n')

	def test_the_sentence_says_when_the_power_flow_changes(self):
		sentences = self.apply('new object=pvsystem.pv1 bus1=site.1.2.3 phases=3 kv=13.8 conn=wye irradiance=0.8 pmpp=110 kva=100 pf=1 daily=pvscaling1\n'
			# - A kVA above Pmpp caps nothing, so the second PVSystem's output is its Pmpp and the power flow stays
			'new object=pvsystem.pv2 bus1=site.1.2.3 phases=3 kv=13.8 irradiance=1 pmpp=10 kva=11 pf=1\n')
		self.assertEqual(self.lines('generator.'), ['new object=generator.solar_pv1_existing bus1=site.1.2.3 phases=3 kv=13.8 kw=110 conn=wye pf=1',
			'new object=generator.solar_pv2_existing bus1=site.1.2.3 phases=3 kv=13.8 kw=10 pf=1'])
		self.assertTrue(sentences[0].endswith('Its irradiance=0.8, kva=100 and daily=pvscaling1 were dropped, and MicrogridUP uses REopt\'s solar '
			'production for the site in place of its load shape. The power flow changes, since the PVSystem\'s output also depended on kva=100 and '
			'irradiance=0.8.'), sentences[0])
		self.assertTrue(sentences[1].endswith('Its irradiance=1 and kva=11 were dropped.'), sentences[1])

	def test_the_clause_reads_opendss_defaults_for_what_the_file_leaves_out(self):
		# - A PVSystem without kVA runs at OpenDSS's 500 kVA. That caps a Pmpp of 600, and with a Pmpp of 50 the panel stays below the default
		#   %cutout of 20 % of it, so the inverter is off. A Pmpp of 400 gives its full output. The other cases are a kvar that the generator drops, a
		#   pf below 1 at a kVA of Pmpp, a temperature curve that is 1 at the default 25 degrees, an efficiency curve, and a disabled PVSystem
		sentences = self.apply(
			'new object=pvsystem.big pf=1 bus1=site.1.2.3 phases=3 kv=12.47 pmpp=600\n'
			'new object=pvsystem.small pf=1 bus1=site.1.2.3 phases=3 kv=12.47 pmpp=50\n'
			'new object=pvsystem.fits pf=1 bus1=site.1.2.3 phases=3 kv=12.47 pmpp=400\n'
			'new object=pvsystem.reactive bus1=site.1.2.3 phases=3 kv=12.47 pmpp=100 kva=120 kvar=10\n'
			'new object=pvsystem.lagging pf=0.9 bus1=site.1.2.3 phases=3 kv=12.47 pmpp=100 kva=100\n'
			'new object=xycurve.pt npts=3 xarray=[0,25,75] yarray=[1.2,1,0.80000000000000004]\n'
			'new object=xycurve.eff npts=3 xarray=[0.10000000000000001,0.5,1] yarray=[0.90000000000000002,0.94999999999999996,0.96999999999999997]\n'
			'new object=pvsystem.warm pf=1 bus1=site.1.2.3 phases=3 kv=12.47 pmpp=100 kva=100 p-tcurve=pt\n'
			'new object=pvsystem.lossy pf=1 bus1=site.1.2.3 phases=3 kv=12.47 pmpp=100 kva=100 effcurve=eff\n'
			'new object=pvsystem.off pf=1 bus1=site.1.2.3 phases=3 kv=12.47 pmpp=50 enabled=yes\n'
			'edit object=pvsystem.off enabled=no\n')
		clauses = {sentence.split(' ')[0]: sentence.partition(' The power flow changes')[2] for sentence in sentences}
		self.assertEqual(clauses, {
			'pvsystem.big': ', since the PVSystem\'s output also depended on kva=500 (OpenDSS\'s default).',
			'pvsystem.small': ', since the PVSystem\'s output also depended on kva=500 (OpenDSS\'s default) and %cutout=20 (OpenDSS\'s default).',
			'pvsystem.fits': '',
			'pvsystem.reactive': ', since the PVSystem\'s output also depended on kvar=10.',
			'pvsystem.lagging': ', since the PVSystem\'s output also depended on kva=100.',
			'pvsystem.warm': '',
			'pvsystem.lossy': ', since the PVSystem\'s output also depended on effcurve=eff.',
			'pvsystem.off': ''})
		self.assertEqual(sentences[1], 'pvsystem.small was replaced by generator.solar_small_existing with kw=50 from its Pmpp, because MicrogridUP '
			'counts existing solar only as a generator named solar_..._existing. The power flow changes, since the PVSystem\'s output also depended on '
			'kva=500 (OpenDSS\'s default) and %cutout=20 (OpenDSS\'s default).')

	def test_a_disabled_pvsystem_stays_disabled_and_loses_its_edit_row(self):
		self.apply('new object=pvsystem.pv1 pf=1 bus1=site.1.2.3 phases=3 kv=0.48 pmpp=50 enabled=yes\n'
			'edit object=pvsystem.pv1 enabled=no\n')
		self.assertEqual(self.lines('pv1'), ['new object=generator.solar_pv1_existing bus1=site.1.2.3 phases=3 kv=0.48 kw=50 pf=1 enabled=no'])

	def test_a_pvsystem_that_cannot_become_a_generator_is_an_error(self):
		problems = self.problems(
			# - A monitor names the first, an InvControl without a list acts on the second, and the third gives no Pmpp
			'new object=pvsystem.pva bus1=site.1.2.3 phases=3 kv=0.48 pmpp=50\n'
			'new object=monitor.pvm element=pvsystem.pva terminal=1 mode=1\n'
			'new object=pvsystem.pvb bus1=site.1.2.3 phases=3 kv=0.48 kva=60\n'
			'new object=xycurve.vv npts=4 yarray=[1,1,-1,-1] xarray=[0.5,0.95,1.05,1.5]\n'
			'new object=invcontrol.ic mode=voltvar vvc_curve1=vv\n')
		self.assertEqual(problems, [
			'The PVSystem "pva" can\'t become the generator "solar_pva_existing", because monitor.pvm and invcontrol.ic (which acts on every PVSystem) '
			'name it. MicrogridUP counts existing solar only as a generator named solar_..._existing. Replace the PVSystem with such a generator and '
			'change what names it, then upload the circuit again.',
			'The PVSystem "pvb" can\'t become the generator "solar_pvb_existing", because invcontrol.ic (which acts on every PVSystem) names it. '
			'MicrogridUP counts existing solar only as a generator named solar_..._existing. Replace the PVSystem with such a generator and change what '
			'names it, then upload the circuit again.'])
		problems = self.problems('new object=pvsystem.pvb bus1=site.1.2.3 phases=3 kv=0.48 kva=60\n'
			'new object=pvsystem.pvc bus1=site.1.2.3 phases=3 kv=0.48 pmpp=60\n'
			'new object=generator.solar_pvc_existing bus1=site.1.2.3 phases=3 kv=0.48 kw=10\n')
		self.assertEqual(problems, [
			'The PVSystem "pvb" gives no Pmpp, which MicrogridUP needs as the kW of the generator that replaces it. Add Pmpp to the PVSystem and upload '
			'the circuit again.',
			'The PVSystem "pvc" can\'t become the generator "solar_pvc_existing", because the circuit has a generator of that name. Rename one of them '
			'and upload the circuit again.'])

	def test_a_storage_gets_the_name_of_a_battery_everywhere_in_the_file(self):
		sentences = self.apply('new object=storage.bess1 pf=1 bus1=site.1.2.3 phases=3 kv=0.48 kwrated=50 kwhrated=200\n'
			'new object=storagecontroller.sc element=line.main elementlist=[bess1] modedischarge=peakshave kwtarget=500\n'
			'new object=monitor.bm element=storage.bess1 terminal=1 mode=3\n'
			'new object=monitor.other element=storage.bess10 terminal=1 mode=3\n')
		self.assertEqual(self.lines('bess1'), [
			'new object=storage.battery_bess1_existing pf=1 bus1=site.1.2.3 phases=3 kv=0.48 kwrated=50 kwhrated=200',
			'new object=storagecontroller.sc element=line.main elementlist=[battery_bess1_existing] modedischarge=peakshave kwtarget=500',
			'new object=monitor.bm element=storage.battery_bess1_existing terminal=1 mode=3',
			# - Another name that starts the same is not renamed
			'new object=monitor.other element=storage.bess10 terminal=1 mode=3'])
		self.assertEqual(sentences, ['storage.bess1 was renamed storage.battery_bess1_existing, because MicrogridUP counts existing storage only under a '
			'name that starts with battery_ and ends with _existing. Its mentions in monitor.bm and storagecontroller.sc were renamed with it.'])

	def test_a_unit_of_a_known_kind_gets_the_ending_existing(self):
		sentences = self.apply('new object=generator.fossil_x bus1=site.1.2.3 phases=3 kv=0.48 kw=50 pf=1\n'
			'new object=monitor.gm element=generator.fossil_x terminal=1 mode=1\n'
			'new object=storage.battery_y bus1=site.1.2.3 phases=3 kv=0.48 kwrated=10 kwhrated=20\n')
		self.assertEqual(self.lines('generator.'), ['new object=generator.fossil_x_existing bus1=site.1.2.3 phases=3 kv=0.48 kw=50 pf=1',
			'new object=monitor.gm element=generator.fossil_x_existing terminal=1 mode=1'])
		self.assertEqual(self.lines('storage.'), ['new object=storage.battery_y_existing bus1=site.1.2.3 phases=3 kv=0.48 kwrated=10 kwhrated=20'])
		self.assertEqual(sentences, [
			'generator.fossil_x was renamed generator.fossil_x_existing, because MicrogridUP runs an existing unit outside the microgrids on its '
			'reference profile only when the name ends with _existing. Its mentions in monitor.gm were renamed with it.',
			'storage.battery_y was renamed storage.battery_y_existing, because MicrogridUP runs an existing unit outside the microgrids on its '
			'reference profile only when the name ends with _existing.'])

	def test_loads_with_their_own_shapes_get_one_sentence_and_no_change(self):
		extra = ''.join(f'new object=load.l{n} bus1=site.1.2.3 phases=3 kv=12.47 kw=10 {shape}=s\n' for n, shape in enumerate(('yearly', 'daily', 'duty', 'yearly')))
		self.clean.write_text(BASE.format(extra=extra))
		before = self.clean.read_text()
		sentences = validation.apply_circuit_conventions(self.clean, self.log)
		self.assertEqual(sentences, ['The loads l0, l1, l2 and 1 more carry their own load shapes, which MicrogridUP does not use. It takes every '
			'load\'s hourly kW from the Load CSV.'])
		self.assertEqual(self.clean.read_text(), before)
		self.assertEqual(self.log.read_text(), sentences[0] + '\n')

	def test_every_error_of_an_upload_comes_in_one_message(self):
		problems = self.problems(
			'new object=generator.dg1 bus1=site.1.2.3 phases=3 kv=12.47 kw=100\n'
			'new object=generator.gen2 bus1=site.1.2.3 phases=3 kv=12.47 kw=100\n'
			# - The storage is renamed first, and its error still names it as the upload does
			'new object=storage.bess2 pf=1 bus1=site.1.2.3 phases=3 kv=12.47\n'
			'new object=storage.battery_b3_existing bus1=site.1.2.3 phases=3 kv=12.47 kwhrated=200\n'
			'new object=indmach012.motor1 bus1=site.1.2.3 phases=3 kv=12.47 kw=50 slip=0.02\n'
			'new object=fault.f1 bus1=site bus2=site.0.0.0 phases=3 r=1000\n'
			'new object=fault.f2 bus1=site bus2=site.0.0.0 phases=3 r=1000 ontime=0\n'
			# - A fault with a later ontime and a disabled fault change no power flow
			'new object=fault.f3 bus1=site bus2=site.0.0.0 phases=3 r=1000 ontime=0.3\n'
			'new object=fault.f4 bus1=site bus2=site.0.0.0 phases=3 r=1000 enabled=yes\n'
			'edit object=fault.f4 enabled=no\n')
		self.assertEqual(problems, [
			'The generators "dg1", "gen2" don\'t say what kind of generator they are. MicrogridUP counts an existing generator only when its name starts '
			'with solar_, wind_ or fossil_ and ends with _existing, such as "fossil_dg1_existing". Rename them in the circuit file and upload it again.',
			'The storage "bess2" gives no kWrated and no kWhrated. MicrogridUP needs kWrated and kWhrated to count an existing battery. Add the missing '
			'ratings to the storage in the circuit file and upload it again.',
			'The storage "battery_b3_existing" gives no kWrated. MicrogridUP needs kWrated and kWhrated to count an existing battery. Add the missing '
			'rating to the storage in the circuit file and upload it again.',
			'The induction machine "motor1" (IndMach012) can\'t be counted by MicrogridUP, as a load or as a generator. Model it as a load in the '
			'circuit file and upload it again.',
			'The fault "f1" shorts the bus "site" in every power flow that MicrogridUP runs. Remove it from the circuit file and upload it again.',
			'The fault "f2" shorts the bus "site" in every power flow that MicrogridUP runs. Remove it from the circuit file and upload it again.'])

	def test_one_generator_of_unknown_kind_reads_in_the_singular(self):
		problems = self.problems('new object=generator.dg1 bus1=site.1.2.3 phases=3 kv=12.47 kw=100\n')
		self.assertEqual(problems, ['The generator "dg1" doesn\'t say what kind of generator it is. MicrogridUP counts an existing generator only when '
			'its name starts with solar_, wind_ or fossil_ and ends with _existing, such as "fossil_dg1_existing". Rename it in the circuit file and '
			'upload it again.'])

	def test_the_conventions_are_one_list_of_changes_notes_and_errors(self):
		kinds = [kind for kind, _, _ in validation.CIRCUIT_CONVENTIONS]
		self.assertEqual(set(kinds), {'change', 'note', 'error'})
		for kind, need, function in validation.CIRCUIT_CONVENTIONS:
			with self.subTest(need=need):
				self.assertTrue(callable(function))
				self.assertEqual(function([], {}), ([], []))


if __name__ == '__main__':
	unittest.main()
