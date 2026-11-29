import 'package:flutter/material.dart';

import '../core/api/api_client.dart';
import '../core/api/api_config.dart';
import '../core/api/api_exception.dart';
import '../core/api/api_session.dart';
import '../core/api/repositories/authentication_repository.dart';
import '../core/api/repositories/authorization_repository.dart';
import '../core/api/repositories/dashboard_repository.dart';
import '../core/api/repositories/demo_repository.dart';
import '../core/api/repositories/hospital_repository.dart';
import '../core/api/repositories/incident_repository.dart';
import '../core/api/repositories/location_repository.dart';
import '../core/api/repositories/reading_repository.dart';
import '../core/api/repositories/verification_repository.dart';
import '../features/auth/presentation/auth_screen.dart';
import '../features/incident/presentation/incident_screen.dart';
import '../features/location/presentation/location_screen.dart';
import '../features/monitoring/presentation/dashboard_overview_controller.dart';
import '../features/monitoring/presentation/dashboard_overview_panel.dart';
import '../features/monitoring/presentation/monitoring_screen.dart';
import '../features/monitoring/presentation/preview_session_controller.dart';
import '../features/verification/presentation/verification_screen.dart';

class SahyogApp extends StatefulWidget {
  const SahyogApp({
    super.key,
    this.apiSession,
    this.dashboardRepository,
    this.authenticationRepository,
    this.demoRepository,
    this.readingRepository,
    this.incidentRepository,
    this.verificationRepository,
    this.hospitalRepository,
    this.locationRepository,
    this.authorizationRepository,
  });

  /// Optional seams for the host's in-memory authentication setup and tests.
  final ApiSession? apiSession;
  final DashboardRepository? dashboardRepository;
  final AuthenticationRepository? authenticationRepository;
  final DemoRepository? demoRepository;
  final ReadingRepository? readingRepository;
  final IncidentRepository? incidentRepository;
  final VerificationRepository? verificationRepository;
  final HospitalRepository? hospitalRepository;
  final LocationRepository? locationRepository;
  final AuthorizationRepository? authorizationRepository;

  @override
  State<SahyogApp> createState() => _SahyogAppState();
}

class _SahyogAppState extends State<SahyogApp> {
  int _currentIndex = 0;
  late final PreviewSessionController _previewController;
  late final ApiSession _apiSession;
  late final DashboardOverviewController _dashboardController;

  ApiClient? _ownedApiClient;
  AuthenticationRepository? _authRepository;
  DemoRepository? _demoRepository;
  ReadingRepository? _readingRepository;
  IncidentRepository? _incidentRepository;
  VerificationRepository? _verificationRepository;
  HospitalRepository? _hospitalRepository;
  LocationRepository? _locationRepository;
  AuthorizationRepository? _authorizationRepository;
  AuthorizationRepository? get authorizationRepository =>
      _authorizationRepository;

  bool _verificationAcknowledged = false;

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
