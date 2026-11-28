import 'package:flutter/material.dart';
import 'package:sahyog_mobile/features/monitoring/domain/sim_scenario.dart';
import 'package:sahyog_mobile/features/monitoring/domain/simulator_heart_rate_source.dart';
import 'package:sahyog_mobile/lib/services/api_client.dart';

/// Root widget for the SAHYOG application.
class SahyogApp extends StatelessWidget {
  const SahyogApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'SAHYOG',
      theme: ThemeData(
        useMaterial3: true,
        colorScheme: ColorScheme.fromSeed(seedColor: Colors.indigo),
      ),
      home const SahyogHome(),
    );
  }
}

/// Home screen with three scenario Play buttons.
class SahyogHome extends StatelessWidget {
  const SahyogHome({super.key});

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Scaffold(
      appBar: AppBar(title: const Text('SAHYOG - Health Monitor')),
      body: Center(
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            const Text(
              'Select a demo scenario:',
              style: TextStyle(fontSize: 18, fontWeight: FontWeight.w500),
            ),
            const SizedBox(height: 24),
            _buildScenarioButton(
              context,
              label: 'NORMAL',
              scenario: SimScenario.normal,
              description: 'No emergency, no anomaly detected',
            ),
            const SizedBox(height: 12),
            _buildScenarioButton(
              context,
              label: 'TRUE ANOMALY',
              scenario: SimScenario.trueAnomaly,
              description: 'Sustained abnormal pattern → detection → verification → escalation',
            ),
            const SizedBox(height: 12),
            _buildScenarioButton(
              context,
              label: 'FALSE ALARM',
              scenario: SimScenario.falseAlarm,
              description: 'Abnormal pattern → confirmation → RESOLVED_FALSE_ALARM',
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildScenarioButton(
    BuildContext context, {
    required String label,
    required SimScenario scenario,
    required String description,
  }) {
    final color = switch (scenario) {
      SimScenario.normal => Colors.green,
      SimScenario.trueAnomaly => Colors.orange,
      SimScenario.falseAlarm => Colors.red,
    };
    return FilledButton.tonal(
      onPressed: () => Navigator.push(
        context,
        MaterialPageRoute(
          builder: (_) => ScenarioScreen(scenario: scenario),
        ),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(
            switch (scenario) {
              SimScenario.normal => Icons.remove,
              SimScenario.trueAnomaly => Icons.warning_amber,
              SimScenario.falseAlarm => Icons.error,
            },
            color: color,
          ),
          const SizedBox(width: 8),
          Text(label),
        ],
      ),
    );
  }
}

/// Screen that runs a single demo scenario.
class ScenarioScreen extends StatefulWidget {
  final SimScenario scenario;

  const ScenarioScreen({required this.scenario, super.key});

  @override
  State<ScenarioScreen> createState() => _ScenarioScreenState();
}

class _ScenarioScreenState extends State<ScenarioScreen> {
  SimScenario? _scenario;
  SimulatorHeartRateSource? _source;
  List<HrSample> _samples = [];
  int _sampleIndex = 0;
  String? _demoRunId;
  String? _incidentId;
  String? _detectionStatus;
  String? _incidentStatus;
  bool _isRunning = false;

  @override
  void initState() {
    super.initState();
    _scenario = widget.scenario;
    _demoRunId = null;
  }

  void _startScenario() async {
    // Start a new demo run on the backend
    final idempotencyKey = 'sahyog-start-${_scenario?.toString() ?? 'unknown'}';
    final demoRunResponse = await apiClient.startDemo(
      scenario: _scenario!,
      idempotencyKey: idempotencyKey,
    );
    setState(() {
      _demoRunId = demoRunResponse.demoRunId;
      _isRunning = true;
      _sampleIndex = 0;
      _incidentId = null;
      _detectionStatus = null;
      _incidentStatus = null;
    });

    // Generate samples and start the simulator
    final source = SimulatorHeartRateSource();
    source.setScenario(_scenario!);
    source.start().then((_) {
      _samples = source.samplesList;
      _sampleIndex = 0;
      _emitNextReading();
    });
  }

  void _emitNextReading() {
    if (!_isRunning || _sampleIndex >= _samples.length) {
      return;
    }

    final sample = _samples[_sampleIndex];
    _submitReading(sample);
    _sampleIndex++;

    // Schedule next reading after a short delay
    // In a real app, this would be driven by the actual reading interval
    Future.delayed(const Duration(seconds: 3), () {
      if (_isRunning) {
        _emitNextReading();
      }
    });
  }

  void _submitReading(HrSample sample) {
    final idempotencyKey = 'sahyog-${_demoRunId}-${_sampleIndex}';
    final response = await apiClient.submitReading(
      heartRateBpm: sample.hr,
      observedAt: sample.ts,
      sourceKind: 'SIMULATED',
      demoRunId: _demoRunId!,
      ingestionIdempotencyKey: idempotencyKey,
      activityContext: sample.activityContext ?? '',
      sourceRecordId: sample.sourceRecordId ?? '',
    );
    _updateStateFromResponse(response);
    print('Submitted reading: ${sample.hr} BPM at ${sample.ts}');
  }

  void _onIAmOk() {
    if (_incidentId == null) return;
    final idempotencyKey = 'sahyog-verification-${_incidentId}';
    final response = await apiClient.verifyIncident(
      incidentId: _incidentId!,
      response: VerificationResponseValue.I_AM_OK,
      idempotencyKey: idempotencyKey,
    );
    _updateStateFromVerification(response);
    print('User confirmed I_AM_OK, backend response: ${response.status}');
  }

  void _handleDetectionStatus(String status) {
    setState(() {
      _detectionStatus = status;
    });
  }

  void _handleIncidentStatus(String status, String? incidentId) {
    setState(() {
      _incidentStatus = status;
      _incidentId = incidentId;
    });
  }

  void _stopScenario() {
    setState(() {
      _isRunning = false;
      _sampleIndex = 0;
      _incidentId = null;
      _detectionStatus = null;
      _incidentStatus = null;
    });
  }

  void _updateStateFromResponse(ReadingResponse response) {
    setState(() {
      _detectionStatus = response.detectionStatus;
      if (response.incidentId != null) {
        _incidentId = response.incidentId;
      }
    });
  }

  void _updateStateFromVerification(IncidentResponse response) {
    setState(() {
      _incidentStatus = response.status;
      if (response.incidentId != null) {
        _incidentId = response.incidentId;
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: Text(_scenario?.toString() ?? 'Scenario'),
        actions: [
          if (_incidentStatus != null)
            Padding(
              padding: const EdgeInsets.only(right: 8.0),
              child: Text(
                _incidentStatus!,
                style: const TextStyle(fontWeight: FontWeight.bold),
              ),
            ),
        ],
      ),
      body: Center(
        child: _buildScenarioContent(),
      ),
    );
  }

  Widget _buildScenarioContent() {
    if (!_isRunning) {
      return const Text(
        'Press the play button on the home screen to start a scenario',
        style: TextStyle(fontSize: 16),
      );
    }

    return Column(
      mainAxisAlignment: MainAxisAlignment.center,
      children: [
        const Text(
          'Scenario: ${_scenario?.toString() ?? 'unknown'}',
          style: TextStyle(fontSize: 18, fontWeight: FontWeight.bold),
        ),
        const SizedBox(height: 24),
        Text(
          'Samples emitted: $_sampleIndex / ${_samples.length}',
          style: const TextStyle(fontSize: 16),
        ),
        const SizedBox(height: 16),
        if (_detectionStatus != null)
          Container(
            padding: const EdgeInsets.all(12),
            color: _detectionStatus == 'NORMAL' ? Colors.green : Colors.orange,
            child: Text(
              'Detection: $_detectionStatus',
              style: const TextStyle(color: Colors.white, fontSize: 16),
            ),
          ),
        const SizedBox(height: 16),
        if (_incidentStatus != null)
          Container(
            padding: const EdgeInsets.all(12),
            color: _incidentStatus == 'RESOLVED_FALSE_ALARM'
                ? Colors.green
                : _incidentStatus == 'ESCALATED'
                    ? Colors.red
                    : Colors.orange,
            child: Text(
              'Incident: $_incidentStatus',
              style: const TextStyle(color: Colors.white, fontSize: 16),
            ),
          ),
        const Spacer(),
        if (_isRunning)
          FilledButton.tonal(
            onPressed: () => _stopScenario(),
            child: const Text('Stop'),
          ),
      ],
    );
  }
}