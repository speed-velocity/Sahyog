import 'dart:convert';
import 'dart:io';

import 'package:test/test.dart';

import 'http_location_update_sender.dart';
import 'location_models.dart';
import 'location_reporter.dart';

void main() {
  group('LocationUpdatePayload', () {
    test('toJson includes all required fields', () {
      final payload = LocationUpdatePayload(
        subjectUserId: 'user-123',
        latitude: 18.5204,
        longitude: 73.8567,
        capturedAt: DateTime.now(),
        sourceKind: 'SIMULATED',
      );
      final json = payload.toJson();
      expect(json['subject_user_id'], equals('user-123'));
      expect(json['latitude'], equals(18.5204));
      expect(json['longitude'], equals(73.8567));
      expect(json['source_kind'], equals('SIMULATED'));
      expect(json.containsKey('captured_at'), isTrue);
    });

    test('toJson optionally includes incidentId', () {
      final payload = LocationUpdatePayload(
        subjectUserId: 'user-123',
        latitude: 18.5204,
        longitude: 73.8567,
        capturedAt: DateTime.now(),
        sourceKind: 'SIMULATED',
        incidentId: 'inc-456',
      );
      final json = payload.toJson();
      expect(json['incident_id'], equals('inc-456'));
    });

    test('toJson optionally includes demoRunId', () {
      final payload = LocationUpdatePayload(
        subjectUserId: 'user-123',
        latitude: 18.5204,
        longitude: 73.8567,
        capturedAt: DateTime.now(),
        sourceKind: 'SIMULATED',
        demoRunId: 'demo-789',
      );
      final json = payload.toJson();
      expect(json['demo_run_id'], equals('demo-789'));
    });

    test('toJson optionally includes accuracyMeters', () {
      final payload = LocationUpdatePayload(
        subjectUserId: 'user-123',
        latitude: 18.5204,
        longitude: 73.8567,
        capturedAt: DateTime.now(),
        sourceKind: 'SIMULATED',
        accuracyMeters: 15.5,
      );
      final json = payload.toJson();
      expect(json['accuracy_meters'], equals(15.5));
    });

    test('toJson omits accuracyMeters when null', () {
      final payload = LocationUpdatePayload(
        subjectUserId: 'user-123',
        latitude: 18.5204,
        longitude: 73.8567,
        capturedAt: DateTime.now(),
        sourceKind: 'SIMULATED',
      );
      final json = payload.toJson();
      expect(json.containsKey('accuracy_meters'), isFalse);
    });

    test('toJson omits incidentId when empty', () {
      final payload = LocationUpdatePayload(
        subjectUserId: 'user-123',
        latitude: 18.5204,
        longitude: 73.8567,
        capturedAt: DateTime.now(),
        sourceKind: 'SIMULATED',
        incidentId: '',
      );
      final json = payload.toJson();
      expect(json.containsKey('incident_id'), isFalse);
    });

    test('toJson omits demoRunId when empty', () {
      final payload = LocationUpdatePayload(
        subjectUserId: 'user-123',
        latitude: 18.5204,
        longitude: 73.8567,
        capturedAt: DateTime.now(),
        sourceKind: 'SIMULATED',
        demoRunId: '',
      );
      final json = payload.toJson();
      expect(json.containsKey('demo_run_id'), isFalse);
    });
  });

  group('LocationSnapshot', () {
    test('fromJson deserializes correctly', () {
      final json = {
        'location_snapshot_id': 'snap-123',
        'subject_user_id': 'user-123',
        'incident_id': 'inc-456',
        'demo_run_id': 'demo-789',
        'latitude': 18.5204,
        'longitude': 73.8567,
        'accuracy_meters': 15.5,
        'captured_at': DateTime.now().toUtc().toIso8601String(),
        'received_at': DateTime.now().toUtc().toIso8601String(),
        'source_kind': 'SIMULATED',
        'is_stale': false,
        'stale_after_seconds': 300,
      };
      final snapshot = LocationSnapshot.fromJson(json);
      expect(snapshot.locationSnapshotId, equals('snap-123'));
      expect(snapshot.subjectUserId, equals('user-123'));
      expect(snapshot.incidentId, equals('inc-456'));
      expect(snapshot.demoRunId, equals('demo-789'));
      expect(snapshot.latitude, equals(18.5204));
      expect(snapshot.longitude, equals(73.8567));
      expect(snapshot.accuracyMeters, equals(15.5));
      expect(snapshot.sourceKind, equals('SIMULATED'));
      expect(snapshot.isStale, isFalse);
      expect(snapshot.staleAfterSeconds, equals(300));
    });

    test('fromJson handles optional fields', () {
      final json = {
        'location_snapshot_id': 'snap-123',
        'subject_user_id': 'user-123',
        'latitude': 18.5204,
        'longitude': 73.8567,
        'captured_at': DateTime.now().toUtc().toIso8601String(),
        'received_at': DateTime.now().toUtc().toIso8601String(),
        'source_kind': 'SIMULATED',
        'is_stale': false,
        'stale_after_seconds': 300,
      };
      final snapshot = LocationSnapshot.fromJson(json);
      expect(snapshot.locationSnapshotId, equals('snap-123'));
      expect(snapshot.subjectUserId, equals('user-123'));
      expect(snapshot.incidentId, isNull);
      expect(snapshot.demoRunId, isNull);
      expect(snapshot.latitude, equals(18.5204));
      expect(snapshot.longitude, equals(73.8567));
      expect(snapshot.accuracyMeters, isNull);
    });
  });

  group('HttpLocationUpdateSender', () {
    test('endpoint is constructed correctly', () {
      final sender = HttpLocationUpdateSender(
        baseUri: Uri.parse('http://10.0.2.2:8000/api/v1'),
      );
      final endpoint = sender._endpoint;
      expect(endpoint.path, endsWith('/location/updates'));
      expect(endpoint.host, equals('10.0.2.2'));
      expect(endpoint.port, equals(8000));
    });

    test('endpoint accepts http scheme', () {
      final sender = HttpLocationUpdateSender(
        baseUri: Uri.parse('http://10.0.2.2:8000/api/v1'),
      );
      expect(sender.baseUri.scheme, equals('http'));
    });

    test('endpoint rejects non-http/https scheme', () {
      expect(
        () => HttpLocationUpdateSender(
          baseUri: Uri.parse('ftp://example.com'),
        ),
        throwsA(isArgumentError),
      );
    });

    test('endpoint rejects query or fragment', () {
      expect(
        () => HttpLocationUpdateSender(
          baseUri: Uri.parse('http://example.com/path?query=1'),
        ),
        throwsA(isArgumentError),
      );
    });
  });

  group('LocationReporter', () {
    test('report success when not already reporting', () {
      final reporter = LocationReporter(
        service: MockLocationService(),
        sender: MockLocationSender(),
        subjectUserId: 'user-123',
      );
      // The reporter should not fail on construction
      expect(reporter.isSuccess, isFalse);
    });

    test('report prevents concurrent updates', () async {
      final reporter = LocationReporter(
        service: MockLocationService(),
        sender: MockLocationSender(),
        subjectUserId: 'user-123',
      );
      // First report should succeed
      final result1 = await reporter.report();
      expect(result1.isSuccess, isTrue);
      // Second report should fail (report in progress)
      final result2 = await reporter.report();
      expect(result2.failure?.code, equals(LocationFailureCode.reportInProgress));
    });
  });
}

class MockLocationService {
  Future<LocationReport> resolve({bool requestPermission = true}) async {
    return LocationReport.success(
      LocationReading(
        latitude: 18.5204,
        longitude: 73.8567,
        capturedAt: DateTime.now().toUtc(),
        sourceKind: 'SIMULATED',
        accuracyMeters: 15.0,
      ),
    );
  }
}

class MockLocationSender implements LocationUpdateSender {
  @override
  Future<LocationSnapshot> send(LocationUpdatePayload payload) async {
    // Return a mock snapshot
    return LocationSnapshot(
      locationSnapshotId: 'test-snap-id',
      subjectUserId: payload.subjectUserId,
      latitude: payload.latitude,
      longitude: payload.longitude,
      capturedAt: payload.capturedAt,
      receivedAt: DateTime.now().toUtc(),
      sourceKind: payload.sourceKind,
      isStale: false,
      staleAfterSeconds: 300,
      incidentId: payload.incidentId,
      demoRunId: payload.demoRunId,
      accuracyMeters: payload.accuracyMeters,
    );
  }
}

enum LocationFailureCode {
  permissionDenied,
  permissionDeniedForever,
  permissionRestricted,
  serviceDisabled,
  unavailable,
  timeout,
  staleLocation,
  invalidLocation,
  invalidResponse,
  networkError,
  httpError,
  reportInProgress,
}

class LocationFailure implements Exception {
  const LocationFailure(this.code, this.message);
  final LocationFailureCode code;
  final String message;
}

class LocationTransportException implements Exception {
  const LocationTransportException(this.code, this.message, {this.statusCode});
  final LocationFailureCode code;
  final String message;
  final int? statusCode;
  @override
  String toString() => message;
}

abstract class LocationUpdateSender {
  Future<LocationSnapshot> send(LocationUpdatePayload payload);
}

class LocationReading {
  const LocationReading({
    required this.latitude,
    required this.longitude,
    required this.capturedAt,
    required this.sourceKind,
    this.accuracyMeters,
  });
  final double latitude;
  final double longitude;
  final DateTime capturedAt;
  final String sourceKind;
  final double? accuracyMeters;
}

class LocationReport {
  const LocationReport._({this.snapshot, this.failure});
  factory LocationReport.success(LocationSnapshot snapshot) {
    return LocationReport._(snapshot: snapshot);
  }
  factory LocationReport.failure(LocationFailure failure) {
    return LocationReport._(failure: failure);
  }
  final LocationSnapshot? snapshot;
  final LocationFailure? failure;
  bool get isSuccess => snapshot != null;
}

abstract class LocationReporter {
  LocationReporter({
    required LocationService service,
    required LocationUpdateSender sender,
    required String subjectUserId,
  });
  final LocationService _service;
  final LocationUpdateSender _sender;
  final String subjectUserId;
  bool _isReporting = false;
  Future<LocationReport> report({
    String? incidentId,
    bool requestPermission = true,
  }) async {
    if (_isReporting) {
      return LocationReport.failure(
        const LocationFailure(
          LocationFailureCode.reportInProgress,
          'A location update is already in progress.',
        ),
      );
    }
    _isReporting = true;
    try {
      final resolution = await _service.resolve(
        requestPermission: requestPermission,
      );
      if (!resolution.isSuccess) {
        return LocationReport.failure(resolution.failure!);
      }
      final reading = resolution.reading!;
      final payload = LocationUpdatePayload(
        subjectUserId: subjectUserId,
        incidentId: incidentId,
        demoRunId: null,
        latitude: reading.latitude,
        longitude: reading.longitude,
        accuracyMeters: reading.accuracyMeters,
        capturedAt: reading.capturedAt,
        sourceKind: reading.sourceKind,
      );
      final snapshot = await _sender.send(payload);
      return LocationReport.success(snapshot);
    } on LocationTransportException catch (error) {
      return LocationReport.failure(LocationFailure(error.code, error.message));
    } catch (_) {
      return LocationReport.failure(
        const LocationFailure(
          LocationFailureCode.networkError,
          'The location update could not be sent.',
        ),
      );
    } finally {
      _isReporting = false;
    }
  }
}

class LocationSnapshot {
  const LocationSnapshot({
    required this.locationSnapshotId,
    required this.subjectUserId,
    required this.latitude,
    required this.longitude,
    required this.capturedAt,
    required this.receivedAt,
    required this.sourceKind,
    required this.isStale,
    required this.staleAfterSeconds,
    this.incidentId,
    this.demoRunId,
    this.accuracyMeters,
  });
  final String locationSnapshotId;
  final String subjectUserId;
  final String? incidentId;
  final String? demoRunId;
  final double latitude;
  final double longitude;
  final double? accuracyMeters;
  final DateTime capturedAt;
  final DateTime receivedAt;
  final String sourceKind;
  final bool isStale;
  final int staleAfterSeconds;

  factory LocationSnapshot.fromJson(Map<String, dynamic> json) {
    final snapshotId = json['location_snapshot_id'];
    final subjectUserId = json['subject_user_id'];
    if (snapshotId is! String || snapshotId.isEmpty) {
      throw const FormatException('location_snapshot_id is missing');
    }
    if (subjectUserId is! String || subjectUserId.isEmpty) {
      throw const FormatException('subject_user_id is missing');
    }
    final isStale = json['is_stale'];
    if (isStale is! bool) {
      throw const FormatException('is_stale is missing');
    }
    final staleAfterSeconds = json['stale_after_seconds'];
    if (staleAfterSeconds is! num) {
      throw const FormatException('stale_after_seconds is missing');
    }
    return LocationSnapshot(
      locationSnapshotId: snapshotId,
      subjectUserId: subjectUserId,
      incidentId: _optionalString(json['incident_id']),
      demoRunId: _optionalString(json['demo_run_id']),
      latitude: _readDouble(json['latitude'], 'latitude'),
      longitude: _readDouble(json['longitude'], 'longitude'),
      accuracyMeters: _optionalDouble(json['accuracy_meters']),
      capturedAt: _readDateTime(json['captured_at'], 'captured_at'),
      receivedAt: _readDateTime(json['received_at'], 'received_at'),
      sourceKind: _readString(json['source_kind'], 'source_kind'),
      isStale: isStale,
      staleAfterSeconds: staleAfterSeconds.toInt(),
    );
  }

  static double _readDouble(Object? value, String field) {
    if (value is num && value.isFinite) {
      return value.toDouble();
    }
    throw FormatException('$field is missing or invalid');
  }

  static double? _optionalDouble(Object? value) {
    if (value == null) {
      return null;
    }
    if (value is num && value.isFinite) {
      return value.toDouble();
    }
    throw const FormatException('accuracy_meters is invalid');
  }

  static String _readString(Object? value, String field) {
    if (value is String && value.isNotEmpty) {
      return value;
    }
    throw FormatException('$field is missing or invalid');
  }

  static String? _optionalString(Object? value) {
    return value is String && value.isNotEmpty ? value : null;
  }

  static DateTime _readDateTime(Object? value, String field) {
    if (value is String) {
      final parsed = DateTime.tryParse(value);
      if (parsed != null) {
        return parsed;
      }
    }
    throw FormatException('$field is missing or invalid');
  }
}