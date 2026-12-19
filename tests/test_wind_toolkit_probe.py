"""The Wind Toolkit probe of the wind step reads a data processing failure of the Wind Toolkit as a passing fault, not as a site without data."""
import json
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import PropertyMock, patch

import microgridup_design as design

PROCESSING_FAILURE = '{"status":400,"errors":["Data processing failure."]}'
NOT_COVERED = '{"status":400,"errors":["No data available at the provided location."]}'


class Answer:
	'''A made-up answer of the Wind Toolkit, with what the probe reads of a requests.Response'''
	def __init__(self, status, text):
		self.status_code = status
		self.text = text
		self.closed = False

	def close(self):
		self.closed = True


class WindToolkitProbeTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.folder = tmp.name
		Path(self.folder, 'allInputData.json').write_text(json.dumps(dict(wind=True, windMax=1000, year=2017)))
		self.logger = logging.getLogger(__name__)

	def wind_step(self, *answers):
		'''Run the wind step of a folder with new wind, with the probe getting the answers in turn, and return the mocks of the requests, the pauses
		and the year of PirateWeather requests'''
		with patch.object(design.requests, 'get', side_effect=list(answers)) as get, patch.object(design.time, 'sleep') as sleep, \
				patch.object(design, '_fetch_pirate_wind_10m', side_effect=RuntimeError('no weather in this test')) as pirate:
			design._maybe_inject_wind_speed_fallback(self.folder, 32.4032, -106.1478, self.logger)
		return get, sleep, pirate

	def test_a_processing_failure_on_every_probe_stops_without_a_year_of_weather_requests(self):
		answers = [Answer(400, PROCESSING_FAILURE) for _ in range(3)]
		with self.assertRaises(design.ReoptRunError) as raised:
			self.wind_step(*answers)
		self.assertEqual(str(raised.exception), 'NREL\'s Wind Toolkit reported a data processing failure each of the 3 times that MicrogridUP checked '
			'whether it has wind data for the site at (32.4032, -106.1478). This is a passing fault of the Wind Toolkit, so run the model again later.')
		self.assertTrue(all(answer.closed for answer in answers))

	def test_the_probe_is_repeated_after_the_pauses_of_reopts_own_request(self):
		# - The probe gets the 2 and 5 second pauses of _run_reopt_model(), and no PirateWeather request follows
		with patch.object(design.requests, 'get', side_effect=[Answer(400, PROCESSING_FAILURE) for _ in range(3)]) as get, \
				patch.object(design.time, 'sleep') as sleep, patch.object(design, '_fetch_pirate_wind_10m') as pirate:
			with self.assertRaises(design.ReoptRunError):
				design._maybe_inject_wind_speed_fallback(self.folder, 32.4032, -106.1478, self.logger)
		self.assertEqual(get.call_count, 3)
		self.assertEqual([call.args for call in sleep.call_args_list], [(2,), (5,)])
		pirate.assert_not_called()

	def test_a_later_answer_decides_coverage(self):
		# - A 200 after the failure means covered, so REopt asks the Wind Toolkit itself and no PirateWeather request is made
		get, sleep, pirate = self.wind_step(Answer(400, PROCESSING_FAILURE), Answer(200, ''))
		self.assertEqual(get.call_count, 2)
		sleep.assert_called_once_with(2)
		pirate.assert_not_called()
		# - A 400 of a site without data after the failure means not covered, so the year of weather is fetched
		get, sleep, pirate = self.wind_step(Answer(400, PROCESSING_FAILURE), Answer(400, NOT_COVERED))
		self.assertEqual(get.call_count, 2)
		pirate.assert_called_once()

	def test_a_400_of_a_site_without_data_is_not_covered_at_once(self):
		get, sleep, pirate = self.wind_step(Answer(400, NOT_COVERED))
		self.assertEqual(get.call_count, 1)
		sleep.assert_not_called()
		pirate.assert_called_once()

	def test_the_text_of_an_answer_other_than_400_is_not_read(self):
		# - The text of a 200 is the download of the wind data, which the probe leaves unread
		answer = Answer(200, '')
		with patch.object(Answer, 'text', new_callable=PropertyMock, side_effect=AssertionError('the text was read'), create=True), \
				patch.object(design.requests, 'get', return_value=answer):
			self.assertTrue(design._wind_toolkit_covers(32.4032, -106.1478, self.logger))
		self.assertTrue(answer.closed)


if __name__ == '__main__':
	unittest.main()
