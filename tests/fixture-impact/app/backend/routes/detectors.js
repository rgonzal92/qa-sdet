const express = require('express');
const service = require('../services/detectorService');

const router = express.Router();

router.get('/api/detectors', (req, res) => res.json(service.list()));
router.get('/api/detectors/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/detectors/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
