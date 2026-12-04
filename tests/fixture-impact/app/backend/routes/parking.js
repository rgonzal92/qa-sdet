const express = require('express');
const service = require('../services/violationService');

const router = express.Router();

router.get('/api/parking', (req, res) => res.json(service.list()));
router.get('/api/parking/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/parking/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
