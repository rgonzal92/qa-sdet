const express = require('express');
const service = require('../services/priorityService');

const router = express.Router();

router.get('/api/transit', (req, res) => res.json(service.list()));
router.get('/api/transit/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/transit/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
